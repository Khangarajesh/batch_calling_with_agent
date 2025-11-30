import asyncio
import subprocess
import io
import pandas as pd
import uvicorn
from typing import Annotated, List
from fastapi import FastAPI, UploadFile, File, Form, HTTPException
from pydantic import BaseModel
from itertools import cycle
from contextlib import asynccontextmanager

# --- Configuration Constants ---
# The global concurrency limit for ALL dispatch commands across the server.
MAX_CONCURRENT_CALLS = 10 

# Default outbound numbers for rotation (if the user doesn't provide a list)
DEFAULT_OUTBOUND_NUMBERS = ['+18001110001', '+18001110002', '+18001110003',
                            '+18001110004', '+18001110005', '+18001110006',
                            '+18001110007', '+18001110008', '+18001110009',
                            '+18001110010'] 
MAX_RETRIES = 2 # Initial attempt + 2 retries = 3 attempts total

# --- Global Shared State ---
# These are initialized before the server starts and shared across all requests.
global_semaphore = asyncio.Semaphore(MAX_CONCURRENT_CALLS)
number_cycler = cycle(DEFAULT_OUTBOUND_NUMBERS)

# --- Application Setup (Lifespan Context) ---

# We use a lifespan context to initialize our global state only once.
@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initializes global resources (semaphore and cycler) for the application."""
    global global_semaphore
    global number_cycler

    # If you needed to dynamically load the numbers, you would do it here.
    number_cycler = cycle(DEFAULT_OUTBOUND_NUMBERS)
    print(f"Server starting: Concurrency limit set to {MAX_CONCURRENT_CALLS}.")
    yield
    print("Server shutting down.")

# Initialize the FastAPI app with the lifespan context
app = FastAPI(title="Phone Number Dispatch API", version="2.0.0", lifespan=lifespan)

# --- Pydantic Models ---
class DispatchResult(BaseModel):
    phone_number: str
    status: str
    output: str
    outbound_number_used: str

class BulkDispatchResponse(BaseModel):
    message: str
    total_numbers: int
    results: List[DispatchResult]

# --- Core Concurrency Logic ---

def execute_lk_dispatch(command: List[str]):
    """
    Synchronous function to run the blocking shell command.
    This MUST be run in a separate thread using asyncio.to_thread().
    """
    try:
        # Execute the command and capture the output
        process = subprocess.run(command, 
                                 capture_output=True, 
                                 text=True, 
                                 check=True) # check=True raises exception for non-zero exit codes
        
        return {
            "status": "SUCCESS",
            "output": process.stdout.strip()
        }

    except subprocess.CalledProcessError as e:
        return {
            "status": "FAILED",
            "output": f"Command failed with error: {e.stderr.strip()}"
        }
        
    except FileNotFoundError:
        return {
            "status": "FAILED",
            "output": "The 'lk' command was not found. Ensure 'lk' is installed and in your system's PATH."
        }
    except Exception as e:
        return {
            "status": "FAILED",
            "output": f"Unexpected error: {str(e)}"
        }

async def async_dispatch_call(
    customer_number: str, 
    agent_name: str, 
    api_key: str, 
    api_secret: str, 
    url: str
) -> DispatchResult:
    """
    The asynchronous worker function implementing the semaphore and retry logic.
    """
    global number_cycler
    
    # --- 1. ACQUIRE THE SEMAPHORE ---
    # This task pauses here if 10 concurrent calls are already running.
    # It will automatically resume when a slot is released.
    await global_semaphore.acquire()
    
    call_succeeded = False
    result_data = None
    from_number_used = ""
    
    try:
        current_attempt = 0
        
        while current_attempt <= MAX_RETRIES:
            current_attempt += 1
            
            # --- 2. GET NEXT OUTBOUND NUMBER (Rotation) ---
            from_number = next(number_cycler)
            from_number_used = from_number

            print(f"Attempt {current_attempt}/{MAX_RETRIES + 1} for {customer_number} from {from_number}")

            # 3. Construct the shell command (now including the rotating outbound number)
            # The 'metadata' field is used here to pass the customer number and the outbound number.
            metadata_json = f'{{"customer_number": "+{customer_number}", "from_number": "{from_number}"}}'
            
            command = [
                "lk", "dispatch", "create",
                "--new-room",
                "--agent-name", agent_name,
                "--metadata", metadata_json,
                "--api-key", api_key,
                "--api-secret", api_secret,
                "--url", url
            ]

            # 4. Execute blocking I/O safely in a separate thread
            result_data = await asyncio.to_thread(execute_lk_dispatch, command)

            # --- 5. Simplified Retry Logic (Based on Command Success) ---
            if result_data["status"] == "SUCCESS":
                call_succeeded = True
                break # Exit the retry loop on successful dispatch

            # For real "No Answer" retries, you would need to monitor the 
            # LiveKit room/call status via a webhook or API after dispatching.
            # Since we can't do that here, we assume any FAILED status requires a retry.
            print(f"Dispatch failed for {customer_number}. Retrying...")
            
            if current_attempt <= MAX_RETRIES:
                # Add a delay between retries to give the system a break
                await asyncio.sleep(5) # 5-second delay between retries

        final_status = result_data["status"] if result_data else "FATAL_ERROR"
        final_output = result_data["output"] if result_data else "No successful dispatch attempts."

    except Exception as e:
        final_status = "CRITICAL_ERROR"
        final_output = f"An unexpected critical error occurred: {str(e)}"

    finally:
        # --- 6. RELEASE THE SEMAPHORE ---
        # This MUST run to allow the next waiting task to acquire a slot.
        global_semaphore.release()

    # Return the final aggregated result
    return DispatchResult(
        phone_number=customer_number,
        status=final_status,
        output=final_output,
        outbound_number_used=from_number_used
    )


# --- API Endpoint ---
@app.post("/dispatch-bulk-calls", response_model=BulkDispatchResponse)
async def dispatch_calls(
    csv_file: Annotated[UploadFile, File(description="CSV file containing 'phone_number' column")],
    agent_name: Annotated[str, Form(description="The name of the agent (e.g., 'botverse')")],
    api_key: Annotated[str, Form(description="The API Key for LiveKit dispatch")],
    api_secret: Annotated[str, Form(description="The API Secret for LiveKit dispatch")],
    url: Annotated[str, Form(description="The LiveKit URL (e.g., 'wss://...')")],
    # The outbound numbers will be optional, defaulting to the global list if not provided
    outbound_numbers: Annotated[str | None, Form(description="Comma-separated list of outbound numbers for rotation (e.g., +15551234, +15555678)")] = None,
):
    """
    Accepts a CSV file and dispatch parameters, and concurrently executes the 
    'lk dispatch create' command for every phone number, limited by a semaphore.
    """
    
    if not csv_file.filename.endswith('.csv'):
        raise HTTPException(status_code=400, detail="Invalid file type. Please upload a CSV file.")

    try:
        content = await csv_file.read()
        df = pd.read_csv(io.StringIO(content.decode('utf-8')))

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error reading or parsing CSV file: {e}")

    if 'phone_number' not in df.columns:
        raise HTTPException(status_code=400, detail="CSV must contain a column named 'phone_number'.")
    
    # Use provided numbers for rotation or the default list
    if outbound_numbers:
        user_numbers = [num.strip() for num in outbound_numbers.split(',') if num.strip()]
        if user_numbers:
            global number_cycler
            number_cycler = cycle(user_numbers)
    
    customer_numbers = df['phone_number'].astype(str).dropna().unique()
    
    # --- CONCURRENT EXECUTION ---
    
    # Create a list of all asynchronous dispatch tasks
    dispatch_tasks = [
        async_dispatch_call(
            customer_number=number,
            agent_name=agent_name,
            api_key=api_key,
            api_secret=api_secret,
            url=url
        )
        for number in customer_numbers
    ]
    
    # Run all tasks concurrently, respecting the MAX_CONCURRENT_CALLS limit
    results: List[DispatchResult] = await asyncio.gather(*dispatch_tasks)
    
    # 7. Return the final response
    return BulkDispatchResponse(
        message=f"Successfully processed {len(results)} unique phone numbers. Max concurrency: {MAX_CONCURRENT_CALLS}.",
        total_numbers=len(results),
        results=results
    )
    
    
if __name__ == "__main__":
    # Note: uvicorn uses multiple processes in reload mode, which means the 
    # global semaphore will be copied into each process. For production (without reload),
    # this will work as intended on a single machine. For a highly distributed
    # system, you'd replace the asyncio.Semaphore with a Redis distributed lock.
    uvicorn.run(
        "app:app", 
        host="0.0.0.0", 
        port=8000, 
        reload=True 
    )
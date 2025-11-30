from fastapi import FastAPI, UploadFile, File, Form, HTTPException
from pydantic import BaseModel
import pandas as pd
import subprocess
import io
from typing import Annotated
import uvicorn

# 1. Initialize the FastAPI app
app = FastAPI(title="Phone Number Dispatch API", version="1.0.0")

# 2. Define the response model for clarity (optional but recommended)
class DispatchResult(BaseModel):
    phone_number: str
    status: str
    output: str

class BulkDispatchResponse(BaseModel):
    message: str
    total_numbers: int
    results: list[DispatchResult]

# 3. Define the core API endpoint
@app.post("/dispatch-bulk-calls", response_model=BulkDispatchResponse)
async def dispatch_calls(
    # Get the CSV file
    csv_file: Annotated[UploadFile, File(description="CSV file containing 'phone_number' column")],
    # Get the other necessary parameters as forms
    agent_name: Annotated[str, Form(description="The name of the agent (e.g., 'botverse')")],
    api_key: Annotated[str, Form(description="The API Key for LiveKit dispatch")],
    api_secret: Annotated[str, Form(description="The API Secret for LiveKit dispatch")],
    url: Annotated[str, Form(description="The LiveKit URL (e.g., 'wss://...')")],
):
    """
    Accepts a CSV file and dispatch parameters to execute the 'lk dispatch create' command 
    for every phone number found in the CSV.
    """
    
    # Check if the uploaded file is a CSV
    if not csv_file.filename.endswith('.csv'):
        raise HTTPException(status_code=400, detail="Invalid file type. Please upload a CSV file.")

    try:
        # Read the contents of the uploaded file
        content = await csv_file.read()
        # Use pandas to read the CSV content from a byte string
        df = pd.read_csv(io.StringIO(content.decode('utf-8')))

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error reading or parsing CSV file: {e}")

    # Check for the required column
    if 'phone_number' not in df.columns:
        raise HTTPException(status_code=400, 
                            detail="CSV must contain a column named 'phone_number'.")
    
    # --- Processing and Command Execution ---
    
    results = []
    
    # Iterate over the phone numbers in the DataFrame
    for number in df['phone_number'].astype(str).dropna().unique():
        
        # 4. Construct the shell command
        # Ensure the phone number is correctly formatted for the metadata JSON
        metadata_json = f'{{"phone_number": "+{number}"}}'
        
        command = [
            "lk", "dispatch", "create",
            "--new-room",
            "--agent-name", agent_name,
            "--metadata", metadata_json,
            "--api-key", api_key,
            "--api-secret", api_secret,
            "--url", url
        ]
        
        # 5. Execute the command
        try:
            # Execute the command and capture the output
            # 'check=True' will raise an exception for non-zero exit codes
            process = subprocess.run(command, 
                                     capture_output=True, 
                                     text=True, 
                                     check=True)
            
            status = "SUCCESS"
            output = process.stdout.strip()

        except subprocess.CalledProcessError as e:
            status = "FAILED"
            output = f"Command failed with error: {e.stderr.strip()}"
            
        except FileNotFoundError:
            status = "FAILED"
            output = "The 'lk' command was not found. Ensure 'lk' is installed and in your system's PATH."
        
        # 6. Store the result
        results.append(DispatchResult(
            phone_number=number,
            status=status,
            output=output
        ))

    # 7. Return the final response
    return BulkDispatchResponse(
        message=f"Successfully processed {len(results)} unique phone numbers.",
        total_numbers=len(results),
        results=results
    )
    
    
if __name__ == "__main__":
    uvicorn.run(
        "app:app", 
        host="0.0.0.0", 
        port=8000, 
        reload=True # Use reload=True for development to auto-restart on code changes
    )
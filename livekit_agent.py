import os
from livekit import agents
from livekit.agents import (
    AgentSession,
    Agent,
    JobContext,
    function_tool,
    RunContext,
    get_job_context,
    cli,
    WorkerOptions,
    RoomInputOptions,
)

from livekit.plugins import (
    openai,
    cartesia,
    silero
)
from livekit.agents import cli
from pathlib import Path
import os
from dotenv import load_dotenv 
import json
from livekit import api
from livekit.plugins.turn_detector.english import EnglishModel
import asyncio
from livekit import rtc 

# IMPORTANT: Replace this with your actual Cartesia API key
CARTESIA_API_KEY = "sk_car_izdxu8rpCTNFKtNif54XaN"
CEREBRAS_API_KEY = "csk-m2vj68xfymfd6xc43wpdmfcp6fr6kwkymfym5n2ny24hfxh5"

# LIVEKIT_URL="wss://botverse-qb8n00g5.livekit.cloud"
# LIVEKIT_API_KEY="APIpRJurHtanNnQ"
# LIVEKIT_API_SECRET="YVIUqRqR6lTzg9c6f4wdce01IIk6RRTrVv0DqLZVD9X"

LIVEKIT_URL="wss://botverse-4f8zscjs.livekit.cloud"
LIVEKIT_API_KEY="APIaxvY2HYJZZZ5"
LIVEKIT_API_SECRET="JNeXcFaOZg8aieA1znaxh0R0qw8bud6XHXA6Hu7Vpe8A"

# Set the API key in environment variables (required for the services to work)
os.environ["CARTESIA_API_KEY"] = CARTESIA_API_KEY
os.environ["CEREBRAS_API_KEY"] = CEREBRAS_API_KEY

print("✅ Libraries imported and API keys configured")
print("🔑 Make sure to replace 'your_cartesia_api_key_here' and 'your_cerebras_api_key_here' with your actual API keys!")


def load_context():
    """Load all files from context directory"""
    context_dir = Path("context")
    context_dir.mkdir(exist_ok=True)

    all_content = ""
    for file_path in context_dir.glob("*"):
        if file_path.is_file():
            try:
                content = file_path.read_text(encoding='utf-8')
                all_content += f"\n=== {file_path.name} ===\n{content}\n"
            except:
                pass

    return all_content.strip() or "No files found"

class SalesAgent(Agent):
    def __init__(self):
        # Load context once at startup
        context = load_context()
        print(f"📄 Loaded context: {len(context)} characters")

        llm = openai.LLM.with_cerebras(model="llama-3.3-70b")
        stt = cartesia.STT()
        tts = cartesia.TTS()
        vad = silero.VAD.load()

        # Put ALL context in system instructions
        instructions = f"""
        You are a sales agent communicating by voice. All text that you return
        will be spoken aloud, so don't use things like bullets, slashes, or any
        other non-pronouncable punctuation.

        You have access to the following company information:

        {context}

        CRITICAL RULES:
        - ONLY use information from the context above
        - If asked about something not in the context, say "I don't have that information"
        - DO NOT make up prices, features, or any other details
        - Quote directly from the context when possible
        - Be a sales agent but only use the provided information
        """

        super().__init__(
            instructions=instructions,
            stt=stt, llm=llm, tts=tts, vad=vad
        )

    # This tells the Agent to greet the user as soon as they join, with some context about the greeting.
    async def on_enter(self):
        self.session.generate_reply(user_input="Give a short, 1 sentence greeting. Offer to answer any questions.")


# async def entrypoint(ctx: JobContext):
#     await ctx.connect()
#     agent = SalesAgent()
#     session = AgentSession()
#     await session.start(room=ctx.room, agent=agent)
    


async def entrypoint(ctx: agents.JobContext):
    
    session = AgentSession(
    turn_detection=EnglishModel(),
    vad=silero.VAD.load(),
    stt=cartesia.STT(),
    # you can also use OpenAI's TTS with openai.TTS()
    tts=cartesia.TTS(),
    llm=openai.LLM.with_cerebras(model="llama-3.3-70b"),
    # you can also use a speech-to-speech model like OpenAI's Realtime API
    # llm=openai.realtime.RealtimeModel()
    )
    
    # start the session first before dialing, to ensure that when the user picks up
    # the agent does not miss anything the user says
    session_started = asyncio.create_task(
        session.start(
            agent=SalesAgent(),
            room=ctx.room,
            room_input_options=RoomInputOptions(
                # enable Krisp background voice and noise removal
                noise_cancellation=None
            ),
        )
    )
    # Check if metadata exists and is not an empty string
    print(f"-------------{ctx.job}---------------")
    if ctx.job.metadata:
        try:
            dial_info = json.loads(ctx.job.metadata)
            print(f"-------------{dial_info}---------------")
            # Use the phone_number here
            phone_number = dial_info.get("phone_number")
            print(f"Received phone number: {phone_number}")

        except json.JSONDecodeError as e:
            # Log the error but continue or abort the job
            print(f"ERROR: Could not decode job metadata: {e}")
            return # Optionally abort the job if required metadata is missing

    else:
        print("WARN: Job metadata is empty. Running agent with defaults.")
        # Define default dial_info or logic here
        # phone_number = "default_number" 
        pass 
    
    # ... (rest of your agent logic)

    # The participant's identity can be anything you want, but this example uses the phone number itself
    sip_participant_identity = phone_number
    if phone_number is not None:
        print(f"-----room name: {ctx.room.name}---------")
        # The outbound call will be placed after this method is executed
        try:
            await ctx.api.sip.create_sip_participant(api.CreateSIPParticipantRequest(
                # This ensures the participant joins the correct room
                room_name=ctx.room.name,

                # This is the outbound trunk ID to use (i.e. which phone number the call will come from)
                # You can get this from LiveKit CLI with `lk sip outbound list`
                sip_trunk_id='ST_xrJY6KkabDZq',

                # The outbound phone number to dial and identity to use
                sip_call_to=phone_number,
                # participant_identity=sip_participant_identity,

                # This will wait until the call is answered before returning
                wait_until_answered=True,
            ))

            print("call picked up successfully")
        except api.TwirpError as e:
            print(f"error creating SIP participant: {e.message}, "
                  f"SIP status: {e.metadata.get('sip_status_code')} "
                  f"{e.metadata.get('sip_status')}",
                  f"------actual erro {e}------")
            ctx.shutdown()
    
    # .. create and start your AgentSession as normal ...

    # Add this guard to ensure the agent only speaks first in an inbound scenario.
    # When placing an outbound call, its more customary for the recipient to speak first
    # The agent will automatically respond after the user's turn has ended.
    if phone_number is None:
        await session.generate_reply(
            instructions="Greet the user and offer your assistance."
        )
            
    


if __name__ == "__main__":
    # Load environment variable
    # Start the application
    cli.run_app(WorkerOptions(entrypoint_fnc=entrypoint, agent_name= "botverse")) 
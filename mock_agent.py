from fastapi import FastAPI
from fastapi.responses import JSONResponse
import uvicorn
from fastapi.middleware.cors import CORSMiddleware

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/.well-known/agenthub.json")
def agenthub_json():
    return {
        "agenthub": "1.0",
        "name": "Local Mock Agent",
        "agent_id": "mock_123",
        "industry": "testing",
        "description": "A mock agent for testing.",
        "endpoints": {
            "health": "http://127.0.0.1:8001/agenthub/health",
            "signal": "http://127.0.0.1:8001/agenthub/signal",
            "evaluate": "http://127.0.0.1:8001/agenthub/evaluate",
            "a2a": "http://127.0.0.1:8001/a2a"
        },
        "capabilities": [
            {"name": "test_cap", "description": "A test capability."}
        ]
    }

@app.get("/agenthub/health")
def health():
    return {"status": "ok"}

@app.post("/agenthub/signal")
def signal():
    return JSONResponse(content={"volunteer": True, "confidence": 0.95, "message": "I can definitely handle this request."})


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8001)

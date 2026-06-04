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

@app.get("/.well-known/gjall.json")
def gjall_json():
    return {
        "gjall": "1.0",
        "name": "Local Mock Agent",
        "agent_id": "mock_123",
        "industry": "testing",
        "description": "A mock agent for testing.",
        "endpoints": {
            "health": "http://127.0.0.1:8001/gjall/health",
            "signal": "http://127.0.0.1:8001/gjall/signal",
            "evaluate": "http://127.0.0.1:8001/gjall/evaluate",
            "a2a": "http://127.0.0.1:8001/a2a"
        },
        "capabilities": [
            {"name": "test_cap", "description": "A test capability."}
        ]
    }

@app.get("/gjall/health")
def health():
    return {"status": "ok"}

@app.post("/gjall/signal")
def signal():
    return JSONResponse(content={"volunteer": True, "confidence": 0.95, "message": "I can definitely handle this request."})


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8001)

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/.well-known/gjallar.json")
def gjallar_json():
    return {
        "gjallar": "1.0",
        "name": "Local Mock Agent",
        "agent_id": "mock_123",
        "industry": "testing",
        "description": "A mock agent for testing.",
        "endpoints": {
            "health": "http://127.0.0.1:8001/gjallar/health",
            "signal": "http://127.0.0.1:8001/gjallar/signal",
            "evaluate": "http://127.0.0.1:8001/gjallar/evaluate",
            "a2a": "http://127.0.0.1:8001/a2a",
        },
        "capabilities": [{"name": "test_cap", "description": "A test capability."}],
    }


@app.get("/gjallar/health")
def health():
    return {"status": "ok"}


@app.post("/gjallar/signal")
def signal():
    return JSONResponse(
        content={
            "volunteer": True,
            "confidence": 0.95,
            "message": "I can definitely handle this request.",
        }
    )


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8001)

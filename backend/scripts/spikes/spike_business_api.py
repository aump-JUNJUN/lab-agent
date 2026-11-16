"""Fake business API used by Spike 3."""

from __future__ import annotations

import uvicorn
from fastapi import FastAPI, Request

app = FastAPI()


@app.get("/whoami")
async def whoami(request: Request):
    return {"authorization": request.headers.get("authorization")}


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=18000, log_level="warning")

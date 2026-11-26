import os
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse

from outboxer.db import Base, engine
from outboxer.dispatcher import Dispatcher
from outboxer.routes import api_router

dispatcher: Dispatcher = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Initialize DB tables
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    # Initialize and start dispatcher
    global dispatcher
    allow_private = os.getenv("OUTBOXER_ALLOW_PRIVATE_HOSTS", "false").lower() in ("1", "true", "yes")
    app.state.allow_private_hosts = allow_private

    dispatcher = Dispatcher(allow_private_hosts=allow_private)
    dispatcher.start()
    yield
    if dispatcher:
        await dispatcher.stop()


app = FastAPI(
    title="outboxer",
    description="A Reliable Webhook Delivery and Event Management Platform",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_router)


@app.get("/healthz")
async def healthz():
    return {"status": "ok", "dispatcher_running": dispatcher.running if dispatcher else False}


@app.get("/", response_class=HTMLResponse)
async def dashboard():
    from outboxer.dashboard_ui import get_dashboard_html
    return get_dashboard_html()

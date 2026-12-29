from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.tasks import router as task_router
from app.api.workers import router as worker_router
from app.config import Settings
from app.db import build_engine, init_db, make_session_factory


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = Settings()
    engine = build_engine(settings.database_url)
    init_db(engine)
    app.state.engine = engine
    app.state.session_factory = make_session_factory(engine)
    yield
    engine.dispose()


app = FastAPI(title="FluxTask", lifespan=lifespan)
app.include_router(task_router, prefix="/api/v1")
app.include_router(worker_router, prefix="/api/v1")


@app.get("/health")
def health():
    return {"status": "ok"}

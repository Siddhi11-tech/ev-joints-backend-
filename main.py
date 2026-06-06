from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from db.engine import engine
import db.models  # noqa: register all ORM models with Base.metadata

from routers import subscription, dashboard, accounting, reports, nudges, notifications, stations


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    await engine.dispose()


app = FastAPI(
    title="EVJoints Admin API",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://localhost:3001",
        "http://localhost:3002",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(subscription.router, prefix="/subscription")
app.include_router(dashboard.router,    prefix="/api")
app.include_router(accounting.router,   prefix="/accounting")
app.include_router(reports.router,      prefix="/reports")
app.include_router(nudges.router,       prefix="/nudges")
app.include_router(notifications.router, prefix="/notifications")
app.include_router(stations.router,     prefix="/stations")


@app.get("/api/health")
async def health():
    return {"status": "ok"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)

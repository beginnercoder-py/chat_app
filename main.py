"""Real-time chat: FastAPI + WebSockets + MongoDB."""
import hashlib
import hmac
import os
import re
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from urllib.parse import urlparse

from bson import ObjectId
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from pymongo import AsyncMongoClient
from pymongo.errors import DuplicateKeyError
from starlette.middleware.sessions import SessionMiddleware

load_dotenv()
db = AsyncMongoClient(os.getenv("MONGO_URI", "mongodb://localhost:27017/"))["chat_app"]
online: dict[str, set[WebSocket]] = {}  # username -> open tabs


@asynccontextmanager
async def lifespan(app):
    await db.users.create_index("username", unique=True)
    await db.messages.create_index([("room", 1), ("at", -1)])
    yield


app = FastAPI(lifespan=lifespan)
app.add_middleware(SessionMiddleware,
                   secret_key=os.getenv("SECRET_KEY") or secrets.token_hex(32),
                   same_site="lax", https_only=os.getenv("COOKIE_SECURE") == "1")
app.mount("/static", StaticFiles(directory="static"), name="static")


class Login(BaseModel):
    username: str = Field(max_length=20)
    password: str = Field(min_length=8, max_length=128)


class Group(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    members: list[str] = Field(max_length=50)


def hash_password(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)


def current_user(request: Request):
    if "user" not in request.session:
        raise HTTPException(401, "Please log in")
    return request.session["user"]


async def room_members(room, me):
    """Who is in a room. Refuses rooms that `me` doesn't belong to."""
    parts = room.split(":")
    members = []
    if parts[0] == "dm" and len(parts) == 3 and parts[1] < parts[2]:
        if await db.users.count_documents({"username": {"$in": parts[1:]}}) == 2:
            members = parts[1:]
    elif parts[0] == "g" and len(parts) == 2 and ObjectId.is_valid(parts[1]):
        group = await db.groups.find_one({"_id": ObjectId(parts[1])})
        members = group["members"] if group else []
    if me not in members:
        raise HTTPException(403, "Not your chat")
    return members


async def send_to(usernames, data):
    for name in usernames:
        for socket in list(online.get(name, ())):
            try:
                await socket.send_json(data)
            except (RuntimeError, WebSocketDisconnect):
                pass  # that tab is closing


@app.get("/")
async def page():
    return FileResponse("static/index.html")


@app.post("/api/register")
async def register(data: Login):
    name = data.username.strip().lower()
    if not re.fullmatch(r"[a-z0-9_]{3,20}", name):
        raise HTTPException(400, "Username: 3-20 letters, numbers or underscores")
    salt = secrets.token_bytes(16)
    try:
        await db.users.insert_one({"username": name, "salt": salt,
                                   "password": hash_password(data.password, salt)})
    except DuplicateKeyError:
        raise HTTPException(409, "Username already taken")
    return {"ok": True}


@app.post("/api/login")
async def login(data: Login, request: Request):
    user = await db.users.find_one({"username": data.username.strip().lower()})
    if not user or not hmac.compare_digest(hash_password(data.password, user["salt"]), user["password"]):
        raise HTTPException(401, "Wrong username or password")
    request.session["user"] = user["username"]
    return {"ok": True}


@app.post("/api/logout")
async def logout(request: Request):
    request.session.clear()
    return {"ok": True}


@app.get("/api/me")
async def me(user: str = Depends(current_user)):
    people = [{"name": u["username"], "online": u["username"] in online}
              async for u in db.users.find({"username": {"$ne": user}})]
    groups = [{"id": str(g["_id"]), "name": g["name"]}
              async for g in db.groups.find({"members": user})]
    return {"me": user, "people": people, "groups": groups}


@app.post("/api/groups")
async def create_group(data: Group, user: str = Depends(current_user)):
    wanted = [m.strip().lower() for m in data.members]
    found = [u["username"] async for u in db.users.find({"username": {"$in": wanted}})]
    members = sorted(set(found) | {user})
    if len(members) < 2:
        raise HTTPException(400, "Add at least one existing user")
    await db.groups.insert_one({"name": data.name.strip(), "members": members})
    await send_to(members, {"type": "refresh"})
    return {"ok": True}


@app.get("/api/messages")
async def history(room: str, user: str = Depends(current_user)):
    await room_members(room, user)
    cursor = db.messages.find({"room": room}, {"_id": 0}).sort("at", -1).limit(100)
    return [m async for m in cursor][::-1]


@app.websocket("/ws")
async def chat(socket: WebSocket):
    user = socket.session.get("user")
    origin = urlparse(socket.headers.get("origin", "")).netloc
    if not user or origin != socket.headers.get("host"):  # blocks other websites
        await socket.close(code=1008)
        return
    await socket.accept()
    online.setdefault(user, set()).add(socket)
    await send_to(list(online), {"type": "presence", "user": user, "online": True})
    try:
        while True:
            data = await socket.receive_json()
            if not isinstance(data, dict):
                continue
            room, text = str(data.get("room", "")), str(data.get("text", "")).strip()[:2000]
            try:
                members = await room_members(room, user)
            except HTTPException:
                continue
            if text:
                message = {"room": room, "sender": user, "text": text,
                           "at": datetime.now(timezone.utc).isoformat()}
                await db.messages.insert_one(dict(message))
                await send_to(members, {"type": "message", **message})
    except (WebSocketDisconnect, ValueError):
        pass
    finally:
        online[user].discard(socket)
        if not online[user]:
            del online[user]
            await send_to(list(online), {"type": "presence", "user": user, "online": False})
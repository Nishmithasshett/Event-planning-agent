"""
NAT tool registration for Event Planning Agent

NAT calling convention (confirmed from source):
  - FunctionInfo.from_fn(input_schema=MyModel) → tells NAT/LLM the schema
  - NAT internally does: MyModel(**raw_dict) then _inner(**model.model_dump())
  - Therefore _inner must accept FLAT KWARGS matching the Pydantic model fields,
    NOT a single `value: MyModel` argument.
"""

import os
import json
import sqlite3
import requests
from datetime import datetime
from typing import Optional, Dict, Any

from pydantic import BaseModel, Field

from nat.cli.register_workflow import register_function
from nat.builder.function_info import FunctionInfo
from nat.builder.builder import Builder
from nat.data_models.function import FunctionBaseConfig
from nat.builder.framework_enum import LLMFrameworkEnum

from langchain_core.messages import SystemMessage, HumanMessage


# ============================================================
# Shared helper — load memory file safely
# ============================================================

def _load_history(storage_path: str) -> list:
    """
    Load conversation history from JSON file.
    Handles: missing file, corrupted JSON, wrong format (list vs dict).
    Always returns a plain list of history entries.
    """
    if not os.path.exists(storage_path):
        return []
    try:
        with open(storage_path, "r") as f:
            data = json.load(f)
        # Correct format: {"history": [...]}
        if isinstance(data, dict):
            history = data.get("history", [])
            return history if isinstance(history, list) else []
        # Legacy / corrupted format: raw list at top level
        if isinstance(data, list):
            return data
        return []
    except (json.JSONDecodeError, IOError):
        return []


def _save_history(storage_path: str, history: list) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(storage_path)), exist_ok=True)
    with open(storage_path, "w") as f:
        json.dump({"history": history}, f, indent=2)


# ============================================================
# Memory Storage
# ============================================================

class MemoryInput(BaseModel):
    action: str = Field(..., description="One of: save, recall, search, clear")
    message: Optional[str] = Field(default="", description="Message to save (required for save)")
    role: Optional[str] = Field(default="user", description="Role: user or assistant")
    query: Optional[str] = Field(default="", description="Search query (required for search)")


class MemoryConfig(
    FunctionBaseConfig,
    name="memory_storage",
):
    storage_path: str = "./memory/conversation_history.json"
    max_history: int = 20


@register_function(config_type=MemoryConfig)
async def memory_storage(config: MemoryConfig, builder: Builder):

    async def _inner(
        action: str,
        message: str = "",
        role: str = "user",
        query: str = "",
    ) -> Dict[str, Any]:

        history = _load_history(config.storage_path)

        if action == "save":
            if not message:
                return {"success": False, "error": "message required for save"}
            history.append({
                "role": role,
                "content": message,
                "timestamp": datetime.now().isoformat(),
            })
            if len(history) > config.max_history:
                history = history[-config.max_history:]
            _save_history(config.storage_path, history)
            return {"success": True, "message": "Memory saved"}

        elif action == "recall":
            return {"success": True, "history": history, "total_messages": len(history)}

        elif action == "search":
            if not query:
                return {"success": False, "error": "query required for search"}
            matches = [h for h in history if query.lower() in h.get("content", "").lower()]
            return {"success": True, "matches": matches, "count": len(matches)}

        elif action == "clear":
            _save_history(config.storage_path, [])
            return {"success": True, "message": "Memory cleared"}

        return {"success": False, "error": f"Unknown action '{action}'. Use: save, recall, search, clear"}

    yield FunctionInfo.from_fn(
        _inner,
        description="Manage conversation memory. Required: action (save|recall|search|clear). "
                    "save also needs: message. search also needs: query.",
        input_schema=MemoryInput,
    )


# ============================================================
# Generate Event Themes
# ============================================================

class GenerateThemesInput(BaseModel):
    event_idea: str = Field(..., description="Description of the event to generate themes for")


class GenerateEventThemesConfig(
    FunctionBaseConfig,
    name="generate_event_themes",
):
    llm_name: str


@register_function(
    config_type=GenerateEventThemesConfig,
    framework_wrappers=[LLMFrameworkEnum.LANGCHAIN],
)
async def generate_event_themes(config: GenerateEventThemesConfig, builder: Builder):

    async def _inner(event_idea: str) -> Dict[str, Any]:

        llm = await builder.get_llm(
            config.llm_name,
            wrapper_type=LLMFrameworkEnum.LANGCHAIN,
        )

        messages = [
            SystemMessage(
                content=(
                    "Generate EXACTLY 5 creative event themes.\n"
                    "Return ONLY a valid JSON array of strings. "
                    "No preamble, no markdown, no explanation."
                )
            ),
            HumanMessage(content=f"Generate themes for {event_idea}"),
        ]

        response = None
        try:
            response = await llm.ainvoke(messages)
            raw = response.content.strip()

            if raw.startswith("```"):
                raw = raw.split("```")[1]
                if raw.lower().startswith("json"):
                    raw = raw[4:]
                raw = raw.strip()

            themes = json.loads(raw)
            if not isinstance(themes, list):
                raise ValueError("Not a JSON array")

            return {"themes": themes[:5]}

        except Exception as e:
            return {
                "themes": [],
                "error": str(e),
                "raw_response": response.content[:300] if response else "no response",
            }

    yield FunctionInfo.from_fn(
        _inner,
        description="Generate 5 creative event themes. Required: event_idea (string describing the event).",
        input_schema=GenerateThemesInput,
    )


# ============================================================
# Filesystem Tool
# ============================================================

class FilesystemInput(BaseModel):
    action: str = Field(..., description="One of: list, read, write")
    filename: Optional[str] = Field(default="", description="Filename for read/write actions")
    content: Optional[str] = Field(default="", description="File content for write action")


class FilesystemConfig(
    FunctionBaseConfig,
    name="filesystem",
):
    allowed_directory: str = "/tmp/event_planning"


@register_function(config_type=FilesystemConfig)
async def filesystem(config: FilesystemConfig, builder: Builder):

    async def _inner(
        action: str,
        filename: str = "",
        content: str = "",
    ) -> Dict[str, Any]:

        allowed_dir = os.path.abspath(config.allowed_directory)
        os.makedirs(allowed_dir, exist_ok=True)

        if action == "list":
            files = os.listdir(allowed_dir)
            return {"success": True, "files": files}

        if action == "read":
            if not filename:
                return {"success": False, "error": "filename required for read"}
            path = os.path.abspath(os.path.join(allowed_dir, filename))
            if not path.startswith(allowed_dir):
                return {"success": False, "error": "Access denied"}
            if not os.path.exists(path):
                return {"success": False, "error": "File not found"}
            with open(path) as f:
                return {"success": True, "content": f.read()}

        if action == "write":
            if not filename:
                return {"success": False, "error": "filename required for write"}
            path = os.path.abspath(os.path.join(allowed_dir, filename))
            if not path.startswith(allowed_dir):
                return {"success": False, "error": "Access denied"}
            with open(path, "w") as f:
                f.write(content)
            return {"success": True, "message": "File saved"}

        return {"success": False, "error": f"Invalid action '{action}'. Use: list, read, write"}

    yield FunctionInfo.from_fn(
        _inner,
        description="File operations. Required: action (list|read|write). "
                    "read and write also need: filename. write also needs: content.",
        input_schema=FilesystemInput,
    )


# ============================================================
# Save Participant
# ============================================================

class SaveParticipantInput(BaseModel):
    name: str = Field(..., description="Full name of the participant")
    email: str = Field(..., description="Email address of the participant")
    company: Optional[str] = Field(default="", description="Company name")
    role: Optional[str] = Field(default="", description="Role or title")
    phone: Optional[str] = Field(default="", description="Phone number")


class SaveParticipantConfig(
    FunctionBaseConfig,
    name="save_participant",
):
    database_path: str = "event_planning.db"


@register_function(config_type=SaveParticipantConfig)
async def save_participant(config: SaveParticipantConfig, builder: Builder):

    async def _inner(
        name: str,
        email: str,
        company: str = "",
        role: str = "",
        phone: str = "",
    ) -> Dict[str, Any]:

        try:
            conn = sqlite3.connect(config.database_path)
            cursor = conn.cursor()

            cursor.execute(
                """CREATE TABLE IF NOT EXISTS participants (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT, email TEXT UNIQUE,
                    company TEXT, role TEXT, phone TEXT,
                    created_at TIMESTAMP
                )"""
            )
            cursor.execute(
                """INSERT INTO participants (name, email, company, role, phone, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (name, email, company, role, phone, datetime.now()),
            )
            conn.commit()
            participant_id = cursor.lastrowid
            conn.close()

            return {"success": True, "message": f"Participant '{name}' saved", "id": participant_id}

        except sqlite3.IntegrityError:
            return {"success": False, "error": f"Email '{email}' already exists"}
        except Exception as e:
            return {"success": False, "error": str(e)}

    yield FunctionInfo.from_fn(
        _inner,
        description="Save a participant to the database. Required: name (string), email (string). "
                    "Optional: company, role, phone.",
        input_schema=SaveParticipantInput,
    )


# ============================================================
# Get Participants
# ============================================================

class GetParticipantsInput(BaseModel):
    limit: int = Field(default=10, description="Maximum number of participants to return")


class GetParticipantsConfig(
    FunctionBaseConfig,
    name="get_participants",
):
    database_path: str = "event_planning.db"


@register_function(config_type=GetParticipantsConfig)
async def get_participants(config: GetParticipantsConfig, builder: Builder):

    async def _inner(limit: int = 10) -> Dict[str, Any]:

        try:
            conn = sqlite3.connect(config.database_path)
            cursor = conn.cursor()

            cursor.execute(
                """CREATE TABLE IF NOT EXISTS participants (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT, email TEXT UNIQUE, company TEXT,
                    role TEXT, phone TEXT, created_at TIMESTAMP
                )"""
            )
            cursor.execute(
                "SELECT id, name, email, company, role FROM participants ORDER BY created_at DESC LIMIT ?",
                (limit,),
            )
            rows = cursor.fetchall()
            cursor.execute("SELECT COUNT(*) FROM participants")
            total = cursor.fetchone()[0]
            conn.close()

            return {
                "participants": [
                    {"id": r[0], "name": r[1], "email": r[2], "company": r[3], "role": r[4]}
                    for r in rows
                ],
                "total_count": total,
            }

        except Exception as e:
            return {"participants": [], "total_count": 0, "error": str(e)}

    yield FunctionInfo.from_fn(
        _inner,
        description="Retrieve participants from the database. Optional: limit (int, default 10).",
        input_schema=GetParticipantsInput,
    )


# ============================================================
# Check Weather
# ============================================================

class WeatherInput(BaseModel):
    city: str = Field(..., description="City name to check weather for")
    country_code: str = Field(default="IN", description="Two-letter country code e.g. IN, US, UK")


class CheckWeatherConfig(
    FunctionBaseConfig,
    name="check_weather",
):
    api_key: Optional[str] = None


@register_function(config_type=CheckWeatherConfig)
async def check_weather(config: CheckWeatherConfig, builder: Builder):

    async def _inner(
        city: str,
        country_code: str = "IN",
    ) -> Dict[str, Any]:

        api_key = config.api_key or os.getenv("OPENWEATHER_API_KEY")
        if not api_key:
            return {"success": False, "error": "Missing OPENWEATHER_API_KEY"}

        try:
            r = requests.get(
                "http://api.openweathermap.org/data/2.5/weather",
                params={
                    "q": f"{city},{country_code}",
                    "appid": api_key,
                    "units": "metric",
                },
                timeout=10,
            )

            if r.status_code != 200:
                return {"success": False, "error": f"API {r.status_code}: {r.text}"}

            data = r.json()
            return {
                "success": True,
                "city": data["name"],
                "temperature_celsius": round(data["main"]["temp"], 1),
                "feels_like_celsius": round(data["main"]["feels_like"], 1),
                "humidity_percent": data["main"]["humidity"],
                "conditions": data["weather"][0]["main"],
                "description": data["weather"][0]["description"],
            }

        except requests.Timeout:
            return {"success": False, "error": "Weather API timed out"}
        except Exception as e:
            return {"success": False, "error": str(e)}

    yield FunctionInfo.from_fn(
        _inner,
        description="Check current weather. Required: city (string). Optional: country_code (default IN).",
        input_schema=WeatherInput,
    )
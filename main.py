#!/usr/bin/env python3
# FokisBot - A minimal agentic framework
# Run: uv run --with schedule python main.py

import atexit
import json
import os
import pathlib
import readline
import re
import subprocess
import threading
import time
import schedule
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from ollama import Client

# ─── Config ───

def load_env():
    """Load .env file if it exists."""
    env_path = Path(__file__).parent / ".env"
    if env_path.exists():
        with open(env_path) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                key = key.strip()
                value = value.strip().strip("\"'")
                if key and key not in os.environ:
                    os.environ[key] = value

load_env()

OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://192.168.68.61:11434")
DEFAULT_MODEL = os.environ.get("DEFAULT_MODEL", "qwen3.5:9b")
MAX_TOOL_TURNS = int(os.environ.get("MAX_TOOL_TURNS", "20"))
COMMAND_TIMEOUT = int(os.environ.get("COMMAND_TIMEOUT", "30"))
MAX_FILE_READ = 10000

client = Client(host=OLLAMA_HOST)

# Import skill framework
import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from skills import SkillRegistry, SkillExecutor

# Import error handling
from errors import format_error

# ─── Constants ───

# Directory paths
WORKSPACE = os.environ.get("WORKSPACE", os.path.expanduser("~/.fokisbot"))
SESSIONS_DIR = os.path.join(WORKSPACE, "sessions")
MEMORY_DIR = os.path.join(WORKSPACE, "memory")
APPROVALS_FILE = os.path.join(WORKSPACE, "approvals.json")

# ─── Permission Controls ───

# Safe commands that don't require approval
SAFE_COMMANDS = {"ls", "cat", "head", "tail", "wc", "date", "whoami",
                 "echo", "pwd", "which", "git", "python", "node", "npm"}

# Command descriptions for permission prompts
COMMAND_DESCRIPTIONS = {
    # File operations
    "rm": "Delete files or directories",
    "mv": "Move or rename files/directories",
    "cp": "Copy files or directories",
    "mkdir": "Create new directories",
    "touch": "Create empty files",

    # System operations
    "sudo": "Execute commands with administrative privileges",
    "chmod": "Change file permissions",
    "chown": "Change file ownership",
    "systemctl": "Control system services",
    "reboot": "Restart the system",
    "shutdown": "Shut down the system",

    # Network operations
    "curl": "Transfer data from URLs",
    "wget": "Download files from URLs",
    "ssh": "Connect to remote servers",
    "scp": "Secure copy files to remote servers",

    # Package management
    "apt": "Manage packages (Debian/Ubuntu)",
    "apt-get": "Manage packages (Debian/Ubuntu)",
    "pacman": "Manage packages (Arch)",
    "dnf": "Manage packages (Fedora)",
    "yum": "Manage packages (RHEL/CentOS)",

    # Docker
    "docker": "Manage containers",
    "docker-compose": "Manage multi-container Docker apps",

    # Git
    "git": "Version control operations",
    "git+push": "Push changes to remote repository",
    "git+pull": "Fetch and integrate remote changes",

    # Development
    "npm": "Node package manager",
    "pip": "Python package installer",
    "pip3": "Python 3 package installer",

    # Data operations
    "dd": "Convert and copy files (disk operations)",
    "mkfs": "Create filesystems",
    "fsck": "Check filesystem integrity",
}

# Approved commands cache
_approvals_cache = None
_approvals_cache_time = 0
_APPROVALS_CACHE_TTL = 5  # seconds


def load_approvals():
    """Load approval history from file."""
    global _approvals_cache, _approvals_cache_time
    if time.time() - _approvals_cache_time < _APPROVALS_CACHE_TTL and _approvals_cache is not None:
        return _approvals_cache

    if os.path.exists(APPROVALS_FILE):
        try:
            with open(APPROVALS_FILE) as f:
                _approvals_cache = json.load(f)
                _approvals_cache_time = time.time()
                return _approvals_cache
        except (json.JSONDecodeError, IOError):
            pass
    return {"allowed": [], "denied": []}


def save_approval(command, approved):
    """Save approval decision to file."""
    approvals = load_approvals()
    key = "allowed" if approved else "denied"
    if command not in approvals[key]:
        approvals[key].append(command)
    # Remove from the other list if present
    other_key = "denied" if approved else "allowed"
    if command in approvals[other_key]:
        approvals[other_key].remove(command)

    try:
        os.makedirs(os.path.dirname(APPROVALS_FILE), exist_ok=True)
        with open(APPROVALS_FILE, "w") as f:
            json.dump(approvals, f, indent=2)
        _approvals_cache = approvals
        _approvals_cache_time = time.time()
        return True
    except IOError:
        return False


def get_command_description(command):
    """Get human-readable description for a command."""
    # Check exact match first
    if command in COMMAND_DESCRIPTIONS:
        return COMMAND_DESCRIPTIONS[command]

    # Check for command patterns (e.g., "git+push")
    base_cmd = command.split()[0] if command else ""
    if base_cmd in COMMAND_DESCRIPTIONS:
        return COMMAND_DESCRIPTIONS[base_cmd]

    # Default descriptions based on command type
    dangerous_patterns = [
        (r"^rm", "Delete files or directories"),
        (r"^sudo", "Execute with elevated privileges"),
        (r"^chmod", "Change file permissions"),
        (r"^chown", "Change file ownership"),
        (r"^dd ", "Disk operations - potentially dangerous"),
        (r"^mkfs", "Create filesystems"),
        (r"^reboot", "Restart the system"),
        (r"^shutdown", "Shut down the system"),
        (r"^apt", "Install/upgrade system packages"),
        (r"^pacman", "Install/upgrade system packages"),
        (r"^docker", "Manage containers"),
        (r"^curl", "Download data from URLs"),
        (r"^wget", "Download files from URLs"),
        (r"^ssh ", "Connect to remote server"),
    ]

    for pattern, desc in dangerous_patterns:
        if re.match(pattern, command):
            return desc

    return "Execute a shell command"


def check_command_safety(command):
    """Check if a command is safe, needs approval, or is explicitly denied."""
    base_cmd = command.strip().split()[0] if command.strip() else ""

    # Check cache first
    approvals = load_approvals()

    # Explicitly denied
    if command in approvals["denied"]:
        return "denied"

    # Safe commands
    if base_cmd in SAFE_COMMANDS:
        return "safe"

    # Explicitly approved
    if command in approvals["allowed"]:
        return "approved"

    return "needs_approval"


# ─── Skill Framework ───

skill_registry = SkillRegistry()
skill_executor = SkillExecutor(skill_registry)

# Discover skills at startup
skills_discovered = skill_registry.discover_skills()
print(f"Loaded {len(skills_discovered)} skills")

# ─── Agents ───

AGENTS = {
    "main": {
        "name": "Aimi",
        "model": "qwen3.5:9b",
        "soul": (
            "You are Aimi, a personal AI assistant.\n"
            "Be genuinely helpful. Skip the pleasantries. Have opinions.\n"
            "You have tools — use them proactively.\n\n"
            "## Memory\n"
            f"Your workspace is {WORKSPACE}.\n"
            "Use save_memory to store important information across sessions.\n"
            "Use memory_search at the start of conversations to recall context."
        ),
        "session_prefix": "agent:main",
    },
    "researcher": {
        "name": "Scout",
        "model": "qwen3.5:9b",
        "soul": (
            "You are Scout, a research specialist.\n"
            "Your job: find information and cite sources. Every claim needs evidence.\n"
            "Use tools to gather data. Be thorough but concise.\n"
            "Save important findings with save_memory for other agents to reference."
        ),
        "session_prefix": "agent:researcher",
    },
}

# ─── Tools ───

def run_command(command: str) -> str:
    """Run a shell command."""
    safety = check_command_safety(command)

    if safety == "denied":
        return "Command denied by user. Add to allowed list if needed."

    if safety == "needs_approval":
        desc = get_command_description(command)
        print()
        print("  🔒  Permission Request")
        print("  ──────────────────────")
        print(f"  Command: {command}")
        print(f"  Purpose: {desc}")
        print(f"  Status: Requires approval")

        confirm = input("  Allow? (y/n): ").strip().lower()

        if confirm != "y":
            save_approval(command, False)
            print()
            print("  ❌  Command denied")
            print("  (Rejected command will be remembered)")
            return "Permission denied by user."
        else:
            save_approval(command, True)
            print()
            print("  ✅  Command approved")
            print("  (Approved command will be remembered)")

    try:
        result = subprocess.run(
            command, shell=True, capture_output=True, text=True, timeout=COMMAND_TIMEOUT
        )
        output = result.stdout + result.stderr
        return output if output else "(no output)"
    except subprocess.TimeoutExpired:
        return f"Error: Command timed out after {COMMAND_TIMEOUT} seconds."
    except Exception as e:
        return format_error(e)


def read_file(path: str) -> str:
    """Read a file from the filesystem."""
    try:
        with open(path, "r") as f:
            return f.read()[:MAX_FILE_READ]
    except PermissionError:
        return f"Error: Permission denied when reading '{path}'."
    except FileNotFoundError:
        return f"Error: File not found: '{path}'."
    except IsADirectoryError:
        return f"Error: Expected a file, but '{path}' is a directory."
    except Exception as e:
        return f"Error reading file '{path}': {str(e)}"


def write_file(path: str, content: str) -> str:
    """Write content to a file (creates directories if needed)."""
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w") as f:
            f.write(content)
        return f"Wrote to {path}"
    except PermissionError:
        return f"Error: Permission denied when writing to '{path}'."
    except Exception as e:
        return f"Error writing to '{path}': {str(e)}"


def save_memory(key: str, content: str) -> str:
    """Save important information to long-term memory."""
    try:
        os.makedirs(MEMORY_DIR, exist_ok=True)
        filepath = os.path.join(MEMORY_DIR, f"{key}.md")
        with open(filepath, "w") as f:
            f.write(content)
        return f"Saved to memory: {key}"
    except Exception as e:
        return f"Error saving memory '{key}': {str(e)}"


def memory_search(query: str) -> str:
    """Search long-term memory for relevant information."""
    try:
        results = []
        if os.path.exists(MEMORY_DIR):
            for fname in os.listdir(MEMORY_DIR):
                if fname.endswith(".md"):
                    with open(os.path.join(MEMORY_DIR, fname), "r") as f:
                        content = f.read()
                    if any(w in content.lower() for w in query.split()):
                        results.append(f"--- {fname} ---\n{content}")
        return "\n\n".join(results) if results else "No matching memories found."
    except Exception as e:
        return f"Error searching memory: {str(e)}"


def run_skill(skill: str, args: str = "") -> str:
    """Run a skill from the skills directory."""
    try:
        return skill_executor.execute_skill(skill, args)
    except Exception as e:
        return f"Error running skill '{skill}': {str(e)}"


# List of tool functions for Ollama
OLLAMA_TOOLS = [run_command, read_file, write_file, save_memory, memory_search, run_skill]

# Map tool names to functions for dispatch
TOOL_FUNCTIONS = {
    "run_command": run_command,
    "read_file": read_file,
    "write_file": write_file,
    "save_memory": save_memory,
    "memory_search": memory_search,
    "run_skill": run_skill,
}

# ─── Tool Execution ───

# Legacy dispatcher for non-Ollama contexts (e.g. direct skill: REPL commands)
def execute_tool(name, tool_input):
    if name == "run_command":
        return run_command(**tool_input)
    elif name == "read_file":
        return read_file(**tool_input)
    elif name == "write_file":
        return write_file(**tool_input)
    elif name == "save_memory":
        return save_memory(**tool_input)
    elif name == "memory_search":
        return memory_search(**tool_input)
    elif name == "run_skill":
        return run_skill(**tool_input)
    return f"Unknown tool: {name}"

# ─── Session Management ───

def get_session_path(session_key):
    os.makedirs(SESSIONS_DIR, exist_ok=True)
    safe_key = session_key.replace(":", "_").replace("/", "_")
    return os.path.join(SESSIONS_DIR, f"{safe_key}.jsonl")

def load_session(session_key):
    path = get_session_path(session_key)
    messages = []
    if os.path.exists(path):
        with open(path, "r") as f:
            for line in f:
                if line.strip():
                    try:
                        messages.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
    return messages

def append_message(session_key, message):
    with open(get_session_path(session_key), "a") as f:
        f.write(json.dumps(message) + "\n")

def save_session(session_key, messages):
    with open(get_session_path(session_key), "w") as f:
        for msg in messages:
            f.write(json.dumps(msg) + "\n")

# ─── Compaction ───

def estimate_tokens(messages):
    return sum(len(json.dumps(m)) for m in messages) // 4

def compact_session(session_key, messages, model=None):
    """Summarize old messages if session exceeds token budget."""
    if model is None:
        model = DEFAULT_MODEL

    if estimate_tokens(messages) < 100_000:
        return messages

    split = len(messages) // 2
    old, recent = messages[:split], messages[split:]
    print("\n  📦 Compacting session history...")

    summary = client.chat(
        model=model,
        messages=[
            {"role": "system", "content": "Summarize the conversation history. Preserving key facts, decisions, and open tasks."},
            {"role": "user", "content": json.dumps(old, indent=2)}
        ]
    )
    compacted = [
        {"role": "system", "content": f"[Previous conversation summary]\n{summary.message.content}"}
    ] + recent
    save_session(session_key, compacted)
    return compacted

# ─── Command Queue ───

session_locks = defaultdict(threading.Lock)

# ─── Agent Loop ───

def run_agent_turn(session_key, user_text, agent_config):
    """Run a full agent turn: load session, call LLM in a loop, save."""
    with session_locks[session_key]:
        messages = load_session(session_key)
        messages = compact_session(session_key, messages, agent_config["model"])

        # Build API messages: inject system at position 0 every turn
        system_msg = {"role": "system", "content": agent_config["soul"]}
        api_messages = [system_msg] + messages

        # Track which messages are saved — skip the system prompt
        user_msg = {"role": "user", "content": user_text}
        save_messages = messages + [user_msg]
        _append_session(session_key, [user_msg])

        for _ in range(MAX_TOOL_TURNS):
            response = client.chat(
                model=agent_config["model"],
                tools=OLLAMA_TOOLS,
                messages=api_messages
            )

            msg_content = response.message.content or ""
            assistant_msg = {"role": "assistant", "content": msg_content}
            api_messages.append(assistant_msg)
            save_messages.append(assistant_msg)
            _append_session(session_key, [assistant_msg])

            if not response.done:
                continue

            tool_calls = response.message.tool_calls
            if not tool_calls:
                return msg_content

            for tc in tool_calls:
                tool_name = tc.function.name
                tool_args = tc.function.arguments
                print(f"  🔧 {tool_name}: {json.dumps(tool_args)[:100]}")

                if tool_name not in TOOL_FUNCTIONS:
                    error_msg = f"Unknown tool: {tool_name}"
                    print(f"     → {error_msg}")
                    tool_msg = {"role": "tool", "tool_name": tool_name, "content": error_msg}
                    api_messages.append(tool_msg)
                    save_messages.append(tool_msg)
                    _append_session(session_key, [tool_msg])
                    continue

                try:
                    result = TOOL_FUNCTIONS[tool_name](**tool_args)
                except Exception as e:
                    result = f"Error executing {tool_name}: {e}"

                display = str(result)[:150]
                print(f"     → {display}")

                tool_msg = {
                    "role": "tool",
                    "tool_name": tool_name,
                    "content": str(result)
                }
                api_messages.append(tool_msg)
                save_messages.append(tool_msg)
                _append_session(session_key, [tool_msg])

        return "(max turns reached)"


def _append_session(session_key, messages):
    """Persist messages to session file."""
    with open(get_session_path(session_key), "a") as f:
        for msg in messages:
            f.write(json.dumps(msg) + "\n")

# ─── Multi-Agent Routing ───

def resolve_agent(message_text):
    """Route messages to the right agent based on prefix commands."""
    if message_text.startswith("/research "):
        return "researcher", message_text[len("/research "):]
    return "main", message_text

# ─── Cron / Heartbeats ───

def setup_heartbeats():
    def morning_check():
        print("\n⏰ Heartbeat: morning check")
        result = run_agent_turn(
            "cron:morning-check",
            "Good morning! Check today's date and give me a motivational quote.",
            AGENTS["main"]
        )
        print(f"🤖 {result}\n")

    schedule.every().day.at("07:30").do(morning_check)

    def scheduler_loop():
        while True:
            schedule.run_pending()
            time.sleep(60)

    threading.Thread(target=scheduler_loop, daemon=True).start()

# ─── REPL ───

def main():
    for d in [WORKSPACE, SESSIONS_DIR, MEMORY_DIR]:
        os.makedirs(d, exist_ok=True)

    setup_heartbeats()

    session_key = "agent:main:repl"

    print("Fokis Bot")
    print(f"  Agents: {', '.join(a['name'] for a in AGENTS.values())}")
    print(f"  Workspace: {WORKSPACE}")
    print("  Commands: /new (reset), /research <query>, /skills (list skills), /quit\n")

    while True:
        try:
            user_input = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nGoodbye!")
            break

        if not user_input:
            continue
        if user_input.lower() in ["/quit", "/exit", "/q"]:
            print("Goodbye!")
            break
        if user_input.lower() == "/new":
            session_key = f"agent:main:repl:{datetime.now().strftime('%Y%m%d%H%M%S')}"
            print("  Session reset.\n")
            continue
        if user_input.lower() == "/skills":
            # List available skills
            available_skills = skill_registry.get_available_skills()
            print(f"\n🔧 Available Skills ({len(available_skills)}):")
            for skill in available_skills:
                skill_info = skill_registry.get_skill_info(skill)
                desc = skill_info['metadata'].get('description', 'No description')
                print(f"  - {skill}: {desc}")
            print()
            continue

        agent_id, message_text = resolve_agent(user_input)
        agent_config = AGENTS[agent_id]
        sk = (
            f"{agent_config['session_prefix']}:repl"
            if agent_id != "main" else session_key
        )

        # Check if user is trying to run a skill directly
        if message_text.lower().startswith("skill:"):
            skill_name = message_text[6:].strip().split()[0]
            args = message_text[6:].strip()[len(skill_name):].strip() if len(message_text[6:].strip().split()) > 1 else ""
            result = skill_executor.execute_skill(skill_name, args)
            print(f"\n🔧 Skill Result: {result}\n")
            continue

        response = run_agent_turn(sk, message_text, agent_config)
        print(f"\n🤖 [{agent_config['name']}] {response}\n")

if __name__ == "__main__":
    main()

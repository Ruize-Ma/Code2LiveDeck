"""Command-line entry point for creating one dynamic presentation."""
from __future__ import annotations

import argparse
import json
import os
import sys
from importlib.resources import files
from pathlib import Path
from urllib.parse import urlsplit

from .agent import run
from .client import APIError, Client, redact
from .tools import ToolRuntime


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description="Create a live HTML presentation using a vision-language agent.")
    prompt = result.add_mutually_exclusive_group(required=True)
    prompt.add_argument("--prompt", help="Presentation request.")
    prompt.add_argument("--prompt-file", type=Path, help="UTF-8 file containing the presentation request.")
    result.add_argument("--output", type=Path, required=True, help="New task directory for deck.html, assets, and local traces.")
    result.add_argument("--base-url", default="http://127.0.0.1:8000/v1", help="OpenAI-compatible API base URL, including /v1.")
    result.add_argument("--model", default="livedeck-27b-sft", help="Model name exposed by the inference server.")
    result.add_argument("--api-key-env", default="MODEL_API_KEY", help="Name of the environment variable holding the API key.")
    result.add_argument("--max-tokens", type=int, default=131072)
    result.add_argument("--max-model-len", type=int, default=0, help="Context limit; 0 queries the server's /models endpoint.")
    result.add_argument("--max-rounds", type=int, default=0, help="Maximum model turns; 0 means unlimited.")
    result.add_argument("--max-identical-streak", type=int, default=0, help="Stop after this many identical tool-call turns; 0 disables the limit.")
    result.add_argument("--temperature", type=float, default=None, help="Sampling temperature; omitted by default.")
    result.add_argument("--no-stream", action="store_true", help="Request complete JSON responses instead of streaming.")
    result.add_argument("--resume", action="store_true", help="Continue an existing task with the same request.")
    result.add_argument("--sandbox-backend", choices=["local", "docker"], default="local")
    result.add_argument("--sandbox-python", default=sys.executable, help="Python interpreter with Playwright and Pillow for local rendering.")
    result.add_argument("--sandbox-image", help="Container image used by the Docker backend.")
    return result


def main(argv: list[str] | None = None) -> int:
    argument_parser = parser()
    args = argument_parser.parse_args(argv)
    if args.max_tokens < 1:
        argument_parser.error("--max-tokens must be positive")
    for name in ("max_model_len", "max_rounds", "max_identical_streak"):
        if getattr(args, name) < 0:
            argument_parser.error(f"--{name.replace('_', '-')} cannot be negative")
    if args.temperature is not None and args.temperature < 0:
        argument_parser.error("--temperature cannot be negative")
    parsed_url = urlsplit(args.base_url)
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
        argument_parser.error("--base-url must be an HTTP(S) URL")
    if parsed_url.username or parsed_url.password:
        argument_parser.error("Use --api-key-env instead of credentials in --base-url")
    try:
        prompt = args.prompt_file.read_bytes().decode("utf-8") if args.prompt_file else args.prompt
    except (OSError, UnicodeError) as error:
        argument_parser.error(f"Cannot read --prompt-file: {error}")
    if not prompt or not prompt.strip():
        argument_parser.error("The presentation request cannot be empty")
    output = args.output.expanduser().resolve()
    if args.resume:
        if not (output / "_trace" / "messages.json").is_file():
            argument_parser.error("--resume requires an existing task with _trace/messages.json")
    elif output.exists():
        argument_parser.error("--output already exists; choose a new directory or use --resume")

    package = files("code2livedeck")
    system = package.joinpath("prompts/system.txt").read_text(encoding="utf-8")
    schemas = json.loads(package.joinpath("prompts/tools.json").read_text(encoding="utf-8"))
    if args.resume:
        try:
            saved = json.loads((output / "_trace" / "messages.json").read_text(encoding="utf-8"))
            if saved[:2] != [{"role": "system", "content": system}, {"role": "user", "content": prompt}]:
                argument_parser.error("Cannot resume with a different system or user prompt")
        except (OSError, ValueError) as error:
            argument_parser.error(f"Cannot load the saved task: {error}")
    api_key = os.environ.get(args.api_key_env, "")
    try:
        if not args.resume:
            output.mkdir(parents=True, exist_ok=False)
        runtime = ToolRuntime(
            output, Path(str(package.joinpath("runtime"))),
            image_endpoint=os.environ.get("IMAGE_GENERATION_ENDPOINT"),
            image_model=os.environ.get("IMAGE_GENERATION_MODEL"),
            image_key=os.environ.get("IMAGE_GENERATION_API_KEY"),
            sandbox_image=args.sandbox_image,
            sandbox_backend=args.sandbox_backend,
            sandbox_python=args.sandbox_python,
        )
        complete = Client(
            args.base_url, args.model, api_key,
            max_tokens=args.max_tokens, max_model_len=args.max_model_len,
            temperature=args.temperature, stream=not args.no_stream,
            event_log=output / "_trace" / "api_events.jsonl",
        )
        report = run(
            {"pair_id": output.name, "prompt": prompt, "target_pages": None},
            system, schemas, runtime, complete,
            max_rounds=args.max_rounds, resume=args.resume,
            max_identical_streak=args.max_identical_streak,
        )
    except (APIError, OSError, ValueError) as error:
        print(f"code2livedeck: {redact(str(error), api_key)}", file=sys.stderr)
        return 2
    print(json.dumps({key: value for key, value in report.items() if key not in {"events", "api_calls"}}, ensure_ascii=False))
    if report["status"] == "completed":
        print(f"Output: {output}")
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())

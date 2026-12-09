"""Local adult-only Suno prototype and standalone OAuth/usage CLI."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from pathlib import Path

from dotenv import load_dotenv

from musepal.generators import SongRequest
from musepal.pipeline import DEFAULT_STYLE, to_device_wav
from musepal.suno import SunoGenerator
from musepal.suno_mcp import McpClient, SunoError, TokenFile, authorize, open_http


def main() -> None:
    load_dotenv(Path(__file__).with_name(".env"))
    parser = argparse.ArgumentParser()
    parser.add_argument("--token-file", type=Path,
                        default=Path(os.getenv("SUNO_TOKEN_FILE", "~/.config/musepal/suno.json")))
    commands = parser.add_subparsers(dest="command", required=True)
    login = commands.add_parser("authorize")
    login.add_argument("--port", type=int, default=8767)
    login.add_argument("--arc", action="store_true", help="open the consent page in Arc on macOS")
    login.add_argument("--generation", action="store_true", help="also request create/spend/download scope")
    commands.add_parser("usage")
    commands.add_parser("tools")
    commands.add_parser("refresh")
    adult = commands.add_parser("adult-cover", help="cover a local recording from an authorized adult")
    adult.add_argument("recording", type=Path)
    adult.add_argument("--out", type=Path, required=True, help="new directory for MP3, WAV and report")
    adult.add_argument("--adult-recording-authorized", action="store_true", required=True)
    adult.add_argument("--approve-download-credit", action="store_true")
    adult.add_argument("--model", default="v6-mini")
    adult.add_argument("--duration", type=float)
    adult.add_argument("--audio-influence", type=float)
    args = parser.parse_args()
    path = args.token_file.expanduser()
    try:
        if args.command == "authorize":
            browser = {"open_browser": lambda url: subprocess.run(["open", "-a", "Arc", url], check=True)}
            authorize(path, port=args.port, generation=args.generation, **(browser if args.arc else {}))
            print("Suno authorization stored in a private file.")
            return
        if args.command == "adult-cover":
            if not args.recording.is_file() or args.recording.suffix.lower() not in {".wav", ".mp3", ".m4a", ".flac"}:
                parser.error("recording must be an existing WAV, MP3, M4A, or FLAC file")
            gen = SunoGenerator(token_file=path, model=args.model, duration=args.duration,
                                audio_influence=args.audio_influence, approve_download=args.approve_download_credit)
            args.out.mkdir(mode=0o700, parents=True, exist_ok=False)
            result = gen.generate_adult(SongRequest(str(args.recording), "", DEFAULT_STYLE),
                                        str(args.out / "cover.mp3"))
            duration = to_device_wav(result.path, str(args.out / "device.wav"))
            report = {"provider": result.provider, "provider_s": result.seconds,
                      "duration_s": duration, **result.meta}
            (args.out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
            print("Saved cover.mp3, device.wav and report.json.")
            return
        with open_http() as http:
            token = TokenFile(path, http)
            mcp = McpClient(http, token)
            if args.command == "refresh":
                token.access(rejected=token.access())
                print("Suno token refreshed. No token was printed.")
            elif args.command == "tools":
                print(json.dumps(mcp.list_tools(), indent=2, ensure_ascii=False))
            else:
                print(json.dumps(mcp.call("account-usage", {}), indent=2, ensure_ascii=False))
    except SunoError as exc:
        parser.exit(1, f"{exc.code}\n")


if __name__ == "__main__":
    main()

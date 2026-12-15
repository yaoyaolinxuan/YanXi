"""Check staged filenames locally, or all introduced paths and the PR title in CI."""
import argparse
import os
from pathlib import PurePosixPath
import re
import subprocess
import sys


TITLE = re.compile(r"(?:feat|fix|refactor|docs|perf|test|chore)(?:\([-\w./]+\))?!?: \S.+")
LOCAL_TOP = {"data", "demo", ".demo", "models", "datasets", "tmp", "dist", "target", "build"}
LOCAL_DIRS = {".local", "node_modules", "venv", "__pycache__", ".pytest_cache", ".idea", ".vscode"}
PRIVATE_NAMES = {"id_rsa", "id_ed25519", "credentials.json", "auth.json"}
PRIVATE_SUFFIXES = (".key", ".pem", ".p12", ".pfx", ".pt", ".pth", ".ckpt", ".safetensors",
                    ".onnx", ".gguf", ".local.json", ".log", ".pdf", ".zip", ".7z", ".tar", ".tar.gz")


def blocked(filename):
    path = PurePosixPath(filename.replace("\\", "/").casefold())
    name = path.name
    if path.parts[0] in LOCAL_TOP or name in PRIVATE_NAMES:
        return True
    if any(part in LOCAL_DIRS or part.startswith(".venv") for part in path.parts[:-1]):
        return True
    if name == ".env" or (name.startswith(".env.") and name != ".env.example"):
        return True
    return name.endswith(PRIVATE_SUFFIXES) or bool(re.search(r"\.(?:db|sqlite\d*)(?:$|[-.])", name))


def git_paths(*args):
    data = subprocess.check_output(["git", *args, "--no-renames", "--diff-filter=AMT",
                                    "--name-only", "-z", "--"])
    return {os.fsdecode(item) for item in data.split(b"\0") if item}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pr", nargs=2, metavar=("BASE", "HEAD"))
    args = parser.parse_args()
    if args.pr:
        if not all(re.fullmatch(r"[0-9a-f]{40}", sha) for sha in args.pr):
            parser.error("Expected two Git commit hashes")
        if not TITLE.fullmatch(os.environ.get("PR_TITLE", "")):
            print("请按贡献指南填写 PR 标题，例如 docs: 更新安装指南", file=sys.stderr)
            return 1
        base, head = args.pr
        paths = git_paths("log", "--format=", "--diff-merges=first-parent", base + ".." + head)
    else:
        paths = git_paths("diff", "--cached")
    rejected = sorted(path for path in paths if blocked(path))
    for path in rejected:
        print("请从提交中移除本机文件或受限资料", repr(path), file=sys.stderr)
    if rejected:
        return 1
    print("通过文件路径检查，共", len(paths), "个路径。请另行核对内容与授权。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

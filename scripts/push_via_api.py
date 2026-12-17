"""通过 GitHub Contents API 推送本地文件，绕开本机 git 协议不通的问题。
使用 gh CLI 已登录的 token（gh api），逐文件 PUT，每个文件一个 commit。
用法：python scripts/push_via_api.py <文件路径> [文件路径...]
"""
import base64
import subprocess
import sys
from pathlib import Path

REPO = "liangtea619/stock-data-verify"
BRANCH = "master"
MESSAGE = "chore: release v2.5 20日板块资金与涨跌停聚合"


def remote_sha(path: str):
    """取远端该文件的 blob sha（存在则用于更新，不存在则创建）。"""
    r = subprocess.run(
        ["gh", "api", f"repos/{REPO}/contents/{path}?ref={BRANCH}", "--jq", ".sha"],
        capture_output=True, text=True,
    )
    return r.stdout.strip() if r.returncode == 0 and len(r.stdout.strip()) == 40 else None


def push_file(local_path: str):
    p = Path(local_path)
    if not p.is_file():
        print(f"SKIP (not found): {local_path}")
        return False
    # API 路径用正斜杠，相对仓库根
    rel = local_path.replace("\\", "/")
    if rel.startswith("./"):
        rel = rel[2:]
    content = base64.b64encode(p.read_bytes()).decode("ascii")
    sha = remote_sha(rel)

    # 用临时 JSON 传 body，避免命令行长度限制（index.json base64 达 2MB）
    import json
    body = {"message": MESSAGE, "content": content, "branch": BRANCH}
    if sha:
        body["sha"] = sha
    tmp = Path("scripts/.push_body.json")
    tmp.write_text(json.dumps(body), encoding="utf-8")

    args = [
        "gh", "api", f"repos/{REPO}/contents/{rel}",
        "--method", "PUT",
        "--input", str(tmp),
        "--jq", ".commit.sha",
    ]
    r = subprocess.run(args, capture_output=True, text=True)
    tmp.unlink(missing_ok=True)
    if r.returncode == 0 and len(r.stdout.strip()) >= 7:
        print(f"OK  {rel}  -> {r.stdout.strip()[:8]}  ({'update' if sha else 'create'})")
        return True
    else:
        print(f"FAIL {rel}: {(r.stderr or r.stdout).strip()[:200]}")
        return False


if __name__ == "__main__":
    files = sys.argv[1:]
    if not files:
        print("usage: python scripts/push_via_api.py <file> [file...]")
        sys.exit(1)
    ok = sum(1 for f in files if push_file(f))
    print(f"\n完成 {ok}/{len(files)} 个文件")
    sys.exit(0 if ok == len(files) else 2)

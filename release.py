"""Publish a new version in one go (for the maintainer - users don't need this).

    python release.py              newest ivanti-vpn-tool*.zip from Downloads
    python release.py some.zip     this one
    python release.py --yes        never ask

Unpacks the zip over this folder, runs the tests, commits, pushes, waits for the tests on GitHub,
creates the release and waits until vpn.exe is attached. It goes on by itself as long as the tests
succeed. It only asks when this folder has changes of its own: they would be overwritten or published.
Stops at the first problem; run it again to continue where it stopped. If the version is already released, it only commits and pushes.
"""
import json
import os
import re
import subprocess
import sys
import time
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parent
sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def stop(text):
    sys.exit(f"\n  ✗ {text}")


def say(text):
    print(f"\n  ● {text}", flush=True)


def run(*cmd, check=True, show=False):
    """Run a command in the repo. Returns its output; stops everything if it fails."""
    try:
        r = subprocess.run(cmd, cwd=REPO, text=True, encoding="utf-8", errors="replace",
                           stdout=None if show else subprocess.PIPE, stderr=None if show else subprocess.STDOUT)
    except FileNotFoundError:
        stop(f"{cmd[0]} isn't installed or not in PATH")
    if check and r.returncode:
        stop(f"{' '.join(cmd[:3])} failed\n{r.stdout or ''}")
    return (r.stdout or "").strip() if check else r.returncode


def ask(question, yes):
    if not yes and input(f"\n  ? {question} (Y/n) ").strip().lower() not in ("", "y", "yes"):
        stop("stopped - nothing was published")


def version_in(text):
    m = re.search(r'^TOOL_VERSION\s*=\s*"([\d.]+)"', text, re.M)
    return m.group(1) if m else stop("no TOOL_VERSION in vpn.py")


def ver_key(v):
    day, _, n = v.partition(".")
    return int(day), int(n or 1)


def newest_zip():
    found = sorted((Path.home() / "Downloads").glob("ivanti-vpn-tool*.zip"), key=lambda p: p.stat().st_mtime)
    return found[-1] if found else stop("no ivanti-vpn-tool*.zip in Downloads")


def unpack(path):
    """The zip's files over this folder (without its top folder). Returns the version."""
    with zipfile.ZipFile(path) as z:
        files = {n.partition("/")[2]: n for n in z.namelist() if not n.endswith("/")}
        if "vpn.py" not in files:
            stop(f"{path.name} doesn't contain the tool")
        new = version_in(z.read(files["vpn.py"]).decode("utf-8"))
        cur = version_in((REPO / "vpn.py").read_text(encoding="utf-8"))
        if ver_key(new) < ver_key(cur):
            stop(f"{path.name} is older (v{new}) than this folder (v{cur})")
        for rel, name in files.items():
            target = (REPO / rel).resolve()
            if REPO not in target.parents or ".git" in Path(rel).parts:
                stop(f"unexpected path in the zip: {name}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(z.read(name))
    return new


def changes(version):
    """The CHANGELOG lines of this version."""
    text = (REPO / "CHANGELOG.md").read_text(encoding="utf-8")
    m = re.search(rf"^## \[{re.escape(version)}\].*?$(.*?)(?=^## \[|\Z)", text, re.M | re.S)
    return [x[2:].strip() for x in m.group(1).splitlines() if x.startswith("- ")] if m else []


def wait_for_run(workflow, matches, what):
    """Wait until GitHub has started the run and then until it has finished."""
    say(f"waiting for {what} on GitHub")
    for _ in range(40):
        runs = json.loads(run("gh", "run", "list", "--workflow", workflow, "--limit", "10",
                              "--json", "databaseId,headSha,headBranch") or "[]")
        hit = next((r for r in runs if matches(r)), None)
        if hit:
            break
        time.sleep(3)
    else:
        stop(f"GitHub didn't start {what} - look at the Actions page")
    if run("gh", "run", "watch", str(hit["databaseId"]), "--exit-status", "--interval", "5", check=False, show=True):
        stop(f"{what} failed - details:  gh run view {hit['databaseId']} --log-failed")


def main():
    args = [a for a in sys.argv[1:] if a != "--yes"]
    yes = "--yes" in sys.argv
    run("gh", "auth", "status")
    if run("git", "branch", "--show-current") != "main":
        stop("this folder isn't on the main branch")
    path = Path(args[0]) if args else newest_zip()

    dirty = run("git", "status", "--porcelain")
    if dirty:
        print("\n  This folder has changes that aren't on GitHub yet:\n" + dirty)
        ask("Continue? The zip overwrites them where they overlap", yes)
    else:
        run("git", "pull", "--ff-only")
    say(f"unpacking {path.name}  ({time.strftime('%d %b %H:%M', time.localtime(path.stat().st_mtime))})")
    version = unpack(path)
    tag = f"v{version}"
    released = bool(run("git", "ls-remote", "--tags", "origin", f"refs/tags/{tag}"))

    say("running the tests here")
    if run(sys.executable, "-X", "utf8", "-m", "unittest", "discover", "-s", "tests", check=False, show=True):
        stop("tests failed - nothing was committed")

    run("git", "add", "-A")
    stat = run("git", "diff", "--cached", "--stat")
    news = changes(version)
    print(f"\n  {tag}" + ("  (already released: this only updates the files on GitHub)" if released else ""))
    print("\n".join(f"    - {x}" for x in news))
    print("\n" + (stat or "  nothing new to commit"))
    say("tests passed - " + ("pushing to GitHub" if released else f"publishing {tag}"))

    if stat:
        title = re.sub(r"[*`]", "", news[0]) if news and not released else "update files"
        title = title if len(title) <= 65 else title[:64].rsplit(" ", 1)[0] + "…"
        run("git", "commit", "-m", f"{tag}: {title}")
    run("git", "push", "origin", "main")
    sha = run("git", "rev-parse", "HEAD")
    wait_for_run("test.yml", lambda r: r["headSha"] == sha, "the tests")
    if released:
        say("done - the files on GitHub are up to date")
        return
    run("gh", "release", "create", tag, "--target", "main", "--title", f"VPN Tool {tag}", "--notes", "See CHANGELOG")
    wait_for_run("release.yml", lambda r: r["headBranch"] == tag, "the build of vpn.exe")
    say(f"{tag} is published - get it with  vpn update")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        stop("stopped")

"""Publish a new version in one go (for the maintainer - users don't need this).

    python release.py              newest ivanti-vpn-tool*.zip from Downloads
    python release.py some.zip     this one
    python release.py --yes        never ask
    python release.py --promote [version]     give the newest (or that) test version to everyone (promote.bat)

Unpacks the zip over this folder, runs the tests, commits, pushes, waits for the tests on GitHub,
creates the release and waits until vpn.exe is attached. It goes on by itself as long as the tests
succeed. It only asks when this folder has changes of its own: they would be overwritten or published.
New versions are published as test versions (pre-releases): only those with "test versions = yes" in
vpn config get them, until you promote one.
Stops at the first problem; run it again to continue where it stopped. If the version is already released, it only commits and pushes.
"""
import calendar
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


def ask(question, yes, no="stopped - nothing was published"):
    if not yes and input(f"\n  ? {question} (Y/n) ").strip().lower() not in ("", "y", "yes"):
        stop(no)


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


def releases():
    """(published releases, newest first; the one users get). [{"v": "20261231.5", "pre": True, ...}]"""
    raw = json.loads(run("gh", "api", "repos/{owner}/{repo}/releases?per_page=100"))
    found = [{"v": r["tag_name"][1:], "pre": r["prerelease"], "at": r["published_at"],
              "files": {a["name"] for a in r["assets"]}}
             for r in raw if not r["draft"] and re.fullmatch(r"v\d+(\.\d+)?", r["tag_name"])]
    found.sort(key=lambda r: ver_key(r["v"]), reverse=True)
    users = json.loads(run("gh", "api", "repos/{owner}/{repo}/releases/latest"))["tag_name"][1:]
    return found, users


FILES = {"vpn.exe", "vpn.py", "vpnlauncher.exe"}


def state_of(tag):
    """What is on GitHub: "" = nothing, "tag" = only the tag, "partly" = a release without all its
    files, "done" = complete. And whether it's the one for everybody (not a test version)."""
    raw = json.loads(run("gh", "api", "repos/{owner}/{repo}/releases?per_page=100"))
    r = next((r for r in raw if r["tag_name"] == tag), None)
    if r:
        done = not r["draft"] and FILES <= {a["name"] for a in r["assets"]}
        return "done" if done else "partly", not r["prerelease"] and not r["draft"]
    return "tag" if run("git", "ls-remote", "--tags", "origin", f"refs/tags/{tag}") else "", False


def publish(tag):
    """Create the release and wait for vpn.exe. GitHub sometimes answers with an error (HTTP 5xx),
    with or without having done the job - so look what is there, clean up and try again."""
    build = "the build of vpn.exe"
    for attempt in range(1, 6):
        state, stable = state_of(tag)
        old = [r for r in runs_of("release.yml") if r["headBranch"] == tag]
        going = next((r for r in old if r["status"] != "completed"), None)
        if state == "done":
            return
        if going:
            return wait_for_run("release.yml", lambda r: r["databaseId"] == going["databaseId"], build)
        if stable:
            stop(f"{tag} is what users have, but its files are missing - look at the Releases page")
        if state:                                        # a leftover: start clean
            say(f"removing the unfinished {tag} from GitHub")
            if state == "partly":
                run("gh", "release", "delete", tag, "--yes", check=False)
            run("git", "push", "origin", f":refs/tags/{tag}", check=False)
            run("git", "tag", "-d", tag, check=False)
        r = subprocess.run(["gh", "release", "create", tag, "--target", "main", "--title", f"VPN Tool {tag}",
                            "--notes", "See CHANGELOG", "--prerelease"],
                           cwd=REPO, text=True, encoding="utf-8", errors="replace",
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if r.returncode == 0:
            seen = {r["databaseId"] for r in old}
            return wait_for_run("release.yml", lambda r: r["headBranch"] == tag and r["databaseId"] not in seen, build)
        if not re.search(r"HTTP 5\d\d|timeout|connection|EOF", r.stdout, re.I):
            stop(f"gh release create failed\n{r.stdout}")
        say(f"GitHub had a problem ({(re.search(r'HTTP 5[0-9][0-9]', r.stdout) or ['no answer'])[0]})"
            f" - trying again in {attempt * 10}s")
        time.sleep(attempt * 10)
    stop("GitHub still has problems (see githubstatus.com) - run this again later, it continues from here")


def ago(stamp):
    hours = (time.time() - calendar.timegm(time.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ"))) / 3600
    return f"{hours * 60:.0f} minutes ago" if hours < 1 else f"{hours:.0f} hours ago" if hours < 48 else f"{hours / 24:.0f} days ago"


def users_line():
    """After a release: how far behind is everyone else?"""
    found, users = releases()
    behind = sum(ver_key(r["v"]) > ver_key(users) for r in found)
    return (f"users are on v{users}, {behind} version{'s' if behind != 1 else ''} behind"
            " - promote.bat gives them the newest" if behind else f"users are on v{users} too")


def promote(version, yes):
    """Turn a test version into the one everybody gets. Nothing is built or uploaded again."""
    found, users = releases()
    print(f"\n  Users are on  v{users}")
    pick = next((r for r in found if r["v"] == version), None) if version else found[0]
    if not pick:
        stop(f"there is no release v{version}")
    if ver_key(pick["v"]) <= ver_key(users):
        stop(f"v{pick['v']} isn't newer than what users have - nothing to promote")
    missing = FILES - pick["files"]
    if missing:
        stop(f"v{pick['v']} isn't complete ({', '.join(sorted(missing))} missing) - is it still being built?")
    tag = f"v{pick['v']}"
    print(f"  Test version  {tag}   (published {ago(pick['at'])})")
    run("git", "fetch", "-q", "--tags")
    log = run("git", "show", f"{tag}:CHANGELOG.md")
    versions = [v for v in re.findall(r"^## \[([\d.]+)\]", log, re.M) if ver_key(users) < ver_key(v) <= ver_key(pick["v"])]
    news = [x for v in versions for x in changes(v, log)]
    print("\n  They will get:\n" + "\n".join(f"    - {x}" for x in news))
    ask(f"Give {tag} to everyone?", yes, "stopped - nothing changed")
    run("gh", "release", "edit", tag, "--prerelease=false", "--latest", "--notes", "\n".join(f"- {x}" for x in news))
    if releases()[1] != pick["v"]:
        stop("GitHub still shows another version as the latest - look at the Releases page")
    say(f"done - users get {tag} with  u  or  vpn update")


def changes(version, text=None):
    """The CHANGELOG lines of this version."""
    text = text or (REPO / "CHANGELOG.md").read_text(encoding="utf-8")
    m = re.search(rf"^## \[{re.escape(version)}\].*?$(.*?)(?=^## \[|\Z)", text, re.M | re.S)
    return [x[2:].strip() for x in m.group(1).splitlines() if x.startswith("- ")] if m else []


def runs_of(workflow):
    return json.loads(run("gh", "run", "list", "--workflow", workflow, "--limit", "20",
                          "--json", "databaseId,headSha,headBranch,status") or "[]")


def wait_for_run(workflow, matches, what):
    """Wait until GitHub has started the run and then until it has finished."""
    say(f"waiting for {what} on GitHub")
    for _ in range(40):
        hit = next((r for r in runs_of(workflow) if matches(r)), None)
        if hit:
            break
        time.sleep(3)
    else:
        stop(f"GitHub didn't start {what} - look at the Actions page")
    if run("gh", "run", "watch", str(hit["databaseId"]), "--exit-status", "--interval", "5", check=False, show=True):
        stop(f"{what} failed - details:  gh run view {hit['databaseId']} --log-failed")


def main():
    args = [a for a in sys.argv[1:] if a not in ("--yes", "--promote")]
    yes = "--yes" in sys.argv
    run("gh", "auth", "status")
    if "--promote" in sys.argv:
        return promote(args[0].lstrip("v") if args else None, yes)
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
    released = state_of(tag)[0] == "done"

    say("running the tests here")
    if run(sys.executable, "-X", "utf8", "-m", "unittest", "discover", "-s", "tests", check=False, show=True):
        stop("tests failed - nothing was committed")

    run("git", "add", "-A")
    stat = run("git", "diff", "--cached", "--stat")
    news = changes(version)
    print(f"\n  {tag}" + ("  (already released: this only updates the files on GitHub)" if released else ""))
    print("\n".join(f"    - {x}" for x in news))
    print("\n" + (stat or "  nothing new to commit"))
    say("tests passed - " + ("pushing to GitHub" if released else f"publishing {tag} as a test version"))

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
    publish(tag)
    say(f"{tag} is published as a test version - get it with  u  or  vpn update")
    say(users_line())


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        stop("stopped")

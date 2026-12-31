"""S4.1 fixed/fixed replay. No public DB arguments, model clients or operational writes."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.assistant_s4_prepare import verify_baseline

ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT / ".tmp-verify/assistant-s41"
LOCK = ROOT / "reports/assistant-s3-drills-20261231/B/lock.json"
IMAGE = "aegis-pg:verify"
WORKER = Path(__file__).with_name("assistant_s41_runtime.py")
BASE = "9884287da9348f6b33dc9014a5608ed738c6ef50"
LOCK_DIGEST = "d206f245b613d5ec1e2d0d5f50e48a8dfdf6744e03fd6b2ca9bdc4b87303f9af"


def digest(file: Path) -> str:
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def save(file: Path, data: dict):
    with file.open("x", encoding="utf8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True)


def pinned_code() -> str:
    if digest(LOCK) != LOCK_DIGEST:
        raise ValueError("Unexpected S3 lock. Never rewrite the reference to match a candidate.")
    paths = [
        "backend/src",
        "contracts",
        "frontend/src",
        "frontend/vite.config.ts",
        "frontend/package*.json",
        "backend/pyproject.toml",
        "backend/scripts/assistant_s4_prepare.py",
        "backend/scripts/assistant_s0*.py",
        "backend/scripts/assistant_s2_duty.py",
        "backend/scripts/external_data",
        "backend/scripts/assistant_s3*.py",
    ]
    subprocess.run(["git", "diff", "--quiet", BASE, "--", *paths], check=True, cwd=ROOT)
    if subprocess.check_output(["git", "ls-files", "--others", "--exclude-standard", "--", *paths], cwd=ROOT):
        raise ValueError("Unexpected files in the fixed runtime")
    return verify_baseline(LOCK)


def private(path: Path) -> Path:
    resolved = path.resolve()
    if not resolved.is_relative_to(ROOT / ".tmp-verify") or resolved == ROOT / ".tmp-verify":
        raise ValueError("Only local private artifacts under .tmp-verify are allowed")
    return resolved


@contextmanager
def postgres(tag: str, image: str, *, restore: bool = False):
    """Launch a database with a new password and entirely volatile storage for one worker."""
    env = dict(os.environ, POSTGRES_PASSWORD=secrets.token_hex(20))
    db = "duty_" + tag
    initial = "bootstrap" if restore else db
    cid = subprocess.check_output(
        [
            "docker",
            "run",
            "--detach",
            "--rm",
            "--pull=never",
            "--name",
            f"aegis-s41-{tag}",
            "--tmpfs",
            "/var/lib/postgresql/data:rw,size=512m",
            "--memory",
            "1g",
            "--log-driver",
            "none",
            "-p",
            "127.0.0.1:55493:5432",
            "-e",
            "POSTGRES_USER=s0",
            "-e",
            f"POSTGRES_DB={initial}",
            "-e",
            "POSTGRES_PASSWORD",
            image,
        ],
        env=env,
        text=True,
    ).strip()
    if not re.fullmatch("[0-9a-f]{64}", cid):
        raise RuntimeError("Docker did not return a container ID")
    try:
        for _ in range(30):
            if subprocess.run(["docker", "exec", cid, "pg_isready", "-h", "127.0.0.1", "-U", "s0", "-d", initial, "-q"]).returncode == 0:
                break
            time.sleep(1)
        else:
            raise TimeoutError("isolated database startup")
        if restore:
            # The image installs PostGIS schemas into its first database. Restore into a blank one.
            subprocess.run(["docker", "exec", cid, "createdb", "-U", "s0", "-T", "template0", db], check=True)
        env.pop("PYTHONHOME", None)
        env.update(
            S2_DUTY_DSN=f"postgresql://s0:{env['POSTGRES_PASSWORD']}@127.0.0.1:55493/{db}",
            PYTHONPATH=str(ROOT / "backend/src"),
            PYTHONUTF8="1",
            PYTHONDONTWRITEBYTECODE="1",
            PYTHON_DOTENV_DISABLED="1",
        )
        yield cid, db, env
    finally:
        subprocess.run(["docker", "stop", "-t", "5", cid], check=True, stdout=subprocess.DEVNULL)


def inventory(folder: Path) -> dict[str, str]:
    return {str(file.relative_to(folder).as_posix()): digest(file) for file in sorted(folder.rglob("*")) if file.is_file()}


def snapshot_files(folder: Path) -> dict[str, str]:
    return {
        name: digest(folder / name)
        for name in (
            "postgres.dump",
            "runs.sqlite.gz",
            "rain.json",
            "archive-drafts.json",
            "paper-comparisons.json",
            "terrain-runs.json",
            "exercise-8964.json",
            "exercise-6119.json",
            "exercise-5039.json",
            "drill-gaps.json",
        )
    }


def worker(env: dict[str, str], out: Path, *args: str):
    subprocess.run([sys.executable, "-B", str(WORKER), "--out", str(out), *args], env=env, cwd=ROOT / "backend", check=True)


def prepare(archive: Path, image: str, baseline: str) -> Path:
    archive = private(archive)
    before = digest(archive)
    tag = secrets.token_hex(4)
    folder = private(WORK / f"duty-{tag}")
    print(f"Creating seed {folder.name}", flush=True)
    with postgres(tag, image) as (cid, db, env):
        worker(env, folder, "--archive", str(archive))
        with (folder / "postgres.dump").open("xb") as stream:
            subprocess.run(
                [
                    "docker",
                    "exec",
                    cid,
                    "pg_dump",
                    "-U",
                    "s0",
                    "-Fc",
                    "--no-owner",
                    "--no-privileges",
                    "--exclude-table-data=operator_keys",
                    "--exclude-table-data=operator_key_attempts",
                    db,
                ],
                stdout=stream,
                check=True,
            )
    if digest(archive) != before:
        raise RuntimeError("Original research archive changed during preparation")
    save(
        folder / "seed.json",
        {"reference": baseline, "image": image, "research_input": before, "worker": digest(WORKER), "artifacts": snapshot_files(folder)},
    )
    print("Seed ready:", folder.name, digest(folder / "seed.json"), flush=True)
    return folder


def verify_seed(folder: Path, pin: str, image: str, baseline: str) -> None:
    if not re.fullmatch("[0-9a-f]{64}", pin) or digest(folder / "seed.json") != pin:
        raise ValueError("Unrecognized seed manifest")
    manifest = json.loads((folder / "seed.json").read_bytes())
    if manifest["reference"] != baseline or manifest["image"] != image or manifest["artifacts"] != snapshot_files(folder):
        raise ValueError("Seed files, image or baseline have changed")


def run_pair(folder: Path, pin: str, image: str, baseline: str, dist: Path):
    from scripts.assistant_s41_checks import differences, fingerprint, results

    if not (dist / "index.html").is_file():
        raise ValueError("Missing production preview")
    preview = fingerprint(inventory(dist))
    harness = {p.name: digest(p) for p in WORKER.parent.glob("assistant_s41*.py")}
    workers = {}
    arms = []
    for label in ("B1", "B2"):
        verify_seed(folder, pin, image, baseline)
        tag = secrets.token_hex(4)
        out = private(WORK / f"duty-{tag}")
        print(f"Starting {label} in {out.name}", flush=True)
        with postgres(tag, image, restore=True) as (cid, db, env):
            with (folder / "postgres.dump").open("rb") as stream:
                subprocess.run(
                    ["docker", "exec", "-i", cid, "pg_restore", "-U", "s0", "-d", db, "--no-owner", "--no-privileges", "--exit-on-error"],
                    stdin=stream,
                    check=True,
                )
            worker(env, out, "--seed", str(folder), "--dist", str(dist))
            workers[label] = {"container": cid[:12], "db": db, "folder": out.name}
        arms.append(results(out))
        if (
            pinned_code() != baseline
            or fingerprint(inventory(dist)) != preview
            or harness != {p.name: digest(p) for p in WORKER.parent.glob("assistant_s41*.py")}
        ):
            raise RuntimeError("Runtime changed during verification")
    verify_seed(folder, pin, image, baseline)
    drift = differences(*arms)
    report = {
        "mode": "fixed/fixed",
        "reference": baseline,
        "snapshot": pin,
        "preview": preview,
        "image": image,
        "arms": workers,
        "harness": harness,
        "runtime_commit": BASE,
        "python": sys.version.split()[0],
        "node": subprocess.check_output(["node", "--version"], text=True).strip(),
        "seed_name": folder.name,
        "sections": [{key: fingerprint(obj) for key, obj in arm.items()} for arm in arms],
        "mismatched": drift,
        "equivalent": not drift,
        "model_trials": 0,
    }
    file = WORK / ("comparison-" + secrets.token_hex(5) + ".json")
    save(file, report)
    print("Comparison:", file.name, report["mismatched"], flush=True)
    if drift:
        raise RuntimeError("Business output mismatch")


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--archive", type=Path, help="Closed, read-only S2 research archive under .tmp-verify")
    mode.add_argument("--seed", type=Path, help="Previously prepared S4.1 private seed directory")
    parser.add_argument("--seed-sha256")
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--dist", type=Path, help="Private production preview built from the frozen frontend")
    args = parser.parse_args()
    if not __debug__ or (args.seed and not args.seed_sha256) or (not args.prepare_only and not args.dist):
        parser.error("Enable assertions, pin reused seeds with --seed-sha256 and supply --dist for replay.")
    baseline = pinned_code()
    image = subprocess.check_output(["docker", "image", "inspect", IMAGE, "--format", "{{.Id}}"], text=True).strip()
    if not re.fullmatch("sha256:[a-f0-9]{64}", image):
        raise RuntimeError("Missing local verification image")
    folder = private(args.seed) if args.seed else prepare(args.archive, image, baseline)
    pin = args.seed_sha256 if args.seed else digest(folder / "seed.json")
    verify_seed(folder, pin, image, baseline)
    if not args.prepare_only:
        run_pair(folder, pin, image, baseline, private(args.dist))


if __name__ == "__main__":
    main()

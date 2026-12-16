"""Start the local Spring receiver, delivery worker and FastAPI after live preflight."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

import httpx
import uvicorn
from app.catalog import DATA, ROOT
from app.extract import Article, process
from app import database
from app.openai_chat import read_key
from scripts import index_db, seed


def maven():
    installed = shutil.which("mvn")
    cached = sorted(
        (Path.home() / ".m2/wrapper/dists").glob(
            "apache-maven-*-bin/*/apache-maven-*/bin/mvn"
        )
    )
    if installed:
        return installed
    if cached:
        return str(cached[-1])
    raise RuntimeError("Maven 3.9 이상을 설치한 뒤 재실행하세요.")


def start_backend():
    env = os.environ.copy()
    env.pop("OPENAI_API_KEY", None)
    home = (
        os.getenv("JAVA_HOME")
        or subprocess.check_output(
            ["/usr/libexec/java_home", "-v", "21"], text=True
        ).strip()
    )
    env["JAVA_HOME"] = home
    subprocess.run(
        [maven(), "-B", "-q", "package", "-DskipTests"],
        cwd=ROOT / "backend",
        env=env,
        check=True,
    )
    proc = subprocess.Popen(
        [home + "/bin/java", "-jar", "target/factor-backend-1.0.0.jar"],
        cwd=ROOT / "backend",
        env=env,
    )
    return proc


def worker(stop):
    while not stop.is_set():
        try:
            database.dispatch()
        except RuntimeError as err:
            print(err, file=sys.stderr)
        stop.wait(15)


def run():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--check", action="store_true", help="verify services, then stop Spring"
    )
    parser.add_argument(
        "--skip-demo", action="store_true", help="no paid synthetic requests"
    )
    args = parser.parse_args()
    read_key()
    index_db.main()
    seed.main()
    with httpx.Client(trust_env=False, timeout=2) as session:
        try:
            session.get("http://127.0.0.1:8082/health")
        except httpx.RequestError:
            pass
        else:
            raise RuntimeError(
                "8082 포트가 이미 사용 중입니다. 중복 실행을 확인하세요."
            )
        proc = start_backend()
        stop = threading.Event()
        try:
            for _ in range(60):
                if proc.poll() is not None:
                    raise RuntimeError("Spring Boot가 시작되지 않았습니다.")
                try:
                    response = session.get("http://127.0.0.1:8082/health")
                    if response.is_success and "batches" in response.json():
                        break
                except httpx.RequestError:
                    pass
                time.sleep(1)
            else:
                raise RuntimeError("Spring Boot 준비 시간 초과")
            if not args.skip_demo:
                article = Article.model_validate_json(
                    (DATA / "samples/extract-v1.json").read_text()
                )
                result = process(article, "rag", False)
                rows = {
                    m["factor_id"]: m
                    for e in result["events"]
                    for m in e["mappings"]
                    if m["ticker"] == "NVDA"
                }
                import json

                print(json.dumps(result, ensure_ascii=False, indent=2))
                if "F80" not in rows or abs(rows["F80"]["value"] - 1 / 3) >= 1e-9:
                    raise RuntimeError("데모의 F80 계산과 관계 문서를 확인하세요.")
                if rows.get("F76", {}).get("status") == "SCORED":
                    print(
                        f"실연결 데모 성공 · OpenAI 응답 2건 · F80 33.33% · F76 {rows['F76']['value']:+.3f}"
                    )
                elif args.check:
                    raise RuntimeError("데모에서 F76 점수가 없어 검토가 필요합니다.")
                else:
                    print(
                        "데모에서 F76 점수가 없어 검토가 필요합니다. 서버는 계속 실행합니다."
                    )
            if not args.check:
                threading.Thread(target=worker, args=(stop,), daemon=True).start()
                uvicorn.run("app.main:app", host="127.0.0.1", port=8002)
        finally:
            stop.set()
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


if __name__ == "__main__":
    try:
        run()
    except (ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        raise SystemExit(str(exc)) from None

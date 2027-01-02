import glob
import hashlib
import json
import os
import re
import shlex
import subprocess
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path
import shutil
from flask import Blueprint, Flask, jsonify, request, send_file

app = Flask(__name__)
asc_emcc_bp = Blueprint("asc_emcc", __name__)

ASC_BIN = os.environ.get("ASC_BIN", "AssetStudioModCLI")
EMCC_BIN = os.environ.get("EMCC_BIN", "emcc")
ASC_HELP_OPT = os.environ.get("ASC_HELP_OPT", "--help")
EMCC_HELP_OPT = os.environ.get("EMCC_HELP_OPT", "--help")

BASE = Path(__file__).resolve().parent
LOG_PATH = BASE / "flask_tunnel.log"

BASE_DIR = Path(r"D:\user\file").resolve()
UP_DIR = (BASE_DIR / "up").resolve()
DL_DIR = (BASE_DIR / "dl").resolve()
INDEX_FILE = (BASE_DIR / "up_index.json").resolve()

UP_DIR.mkdir(parents=True, exist_ok=True)
DL_DIR.mkdir(parents=True, exist_ok=True)

TMP_DIR = "download_tasks"
os.makedirs(TMP_DIR, exist_ok=True)


def log_event(msg: str) -> None:
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} | {msg}"
    with LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(line + "\n")
    print(line, flush=True)


def get_task_paths(task_id: str) -> tuple[str, str]:
    safe_id = "".join(c for c in task_id if c.isalnum() or c == "-")
    video_path = os.path.join(TMP_DIR, f"{safe_id}.mp4")
    log_path = os.path.join(TMP_DIR, f"{safe_id}.log")
    return video_path, log_path


def load_index() -> dict:
    if not INDEX_FILE.is_file():
        return {}
    try:
        return json.loads(INDEX_FILE.read_text(encoding="utf-8"))
    except Exception as e:
        log_event(f"[LOG] WARN [index]: load failed -> {e}")
        return {}


def save_index(data: dict) -> None:
    INDEX_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def resolve_inside_dir(raw_path: str, allowed_root: Path) -> Path | None:
    cleaned = raw_path.strip().strip('"').strip("'")
    if not cleaned:
        return None
    candidate = Path(cleaned)
    if not candidate.is_absolute():
        candidate = BASE_DIR / candidate
    resolved = candidate.resolve()
    root_resolved = allowed_root.resolve()
    if resolved == root_resolved or root_resolved not in resolved.parents:
        log_event(f"[LOG] BLOCKED [/dl]: outside {root_resolved} -> {resolved}")
        return None
    return resolved


@app.post("/up")
def upload_hashed():
    if "file" not in request.files:
        return jsonify({"error": "file field is required"}), 400

    upload = request.files["file"]
    orig_name = os.path.basename(upload.filename or "")
    if not orig_name:
        return jsonify({"error": "invalid filename"}), 400

    raw_bytes = upload.read()
    digest = hashlib.sha256(raw_bytes).hexdigest()

    ext = Path(orig_name).suffix.lower()
    if ext and not re.fullmatch(r"\.[a-z0-9]{1,10}", ext):
        ext = ""

    stored_name = f"{digest}{ext}"
    target = (UP_DIR / stored_name).resolve()
    if UP_DIR not in target.parents:
        return jsonify({"error": "forbidden path"}), 403

    target.write_bytes(raw_bytes)

    index = load_index()
    prev_names = index.get(digest, {}).get("orig_names", [])
    if orig_name not in prev_names:
        prev_names.append(orig_name)

    index[digest] = {
        "orig_name": orig_name,
        "orig_names": prev_names,
        "stored_name": stored_name,
        "ext": ext,
    }
    save_index(index)

    log_event(f"[LOG] ACTION [/up]: {orig_name} -> {stored_name}")
    return jsonify({orig_name: digest}), 200


@app.get("/dl")
def download_file():
    raw_path = request.args.get("path", "")
    target = resolve_inside_dir(raw_path, DL_DIR)
    if target is None:
        return jsonify({"error": "forbidden path", "path": raw_path}), 403

    if not target.is_file():
        log_event(f"[LOG] MISS [/dl]: not found -> {target}")
        return jsonify({"error": "file not found", "path": str(target)}), 404

    log_event(f"[LOG] ACTION [/dl]: send -> {target}")
    return send_file(target, as_attachment=True)



@asc_emcc_bp.route("/ASC", methods=["GET"])
def run_asc():
    option = request.args.get("op")
    if not option:
        cmd = [ASC_BIN, ASC_HELP_OPT]
        log_event(f"[LOG] ACTION [/ASC]: help -> cmd={cmd}")
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
            log_event(f"[LOG] RESULT [/ASC]: returncode={proc.returncode}")
            return jsonify({
                "route": "/ASC",
                "op": None,
                "help_fallback": True,
                "cmd": cmd,
                "returncode": proc.returncode,
                "stdout": proc.stdout,
                "stderr": proc.stderr,
            }), (200 if proc.returncode == 0 else 500)
        except Exception as e:
            log_event(f"[LOG] ERROR [/ASC]: {str(e)}")
            return jsonify({"error": "ASC execution failed", "details": str(e)}), 500

    tokens = shlex.split(option, posix=False)
    raw_hash = tokens[0].strip('"').strip("'")
    if not re.fullmatch(r"[0-9a-fA-F]{8,64}", raw_hash):
        return jsonify({"error": "invalid hash token", "op": option}), 400

    digest = raw_hash.lower()
    index = load_index()
    meta = index.get(digest)
    if not meta:
        return jsonify({"error": "hash not found in up", "hash": digest}), 404

    input_path = (UP_DIR / meta["stored_name"]).resolve()
    if not input_path.is_file():
        return jsonify({"error": "stored file missing", "hash": digest}), 404

    out_name = f"asc_{digest[:12]}"
    extra_args: list[str] = []
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if tok in ("-o", "--output") and i + 1 < len(tokens):
            out_name = os.path.basename(tokens[i + 1].strip('"').strip("'")) or out_name
            i += 2
            continue
        extra_args.append(tok)
        i += 1

    out_dir = (DL_DIR / out_name).resolve()
    if DL_DIR not in out_dir.parents and out_dir != DL_DIR:
        return jsonify({"error": "forbidden output path"}), 403
    out_dir.mkdir(parents=True, exist_ok=True)

    cmd = [ASC_BIN, str(input_path), "-o", str(out_dir), *extra_args]
    log_event(f"[LOG] ACTION [/ASC]: cmd={cmd}")

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        log_event(f"[LOG] RESULT [/ASC]: returncode={proc.returncode}")
        if proc.returncode != 0:
            log_event(f"[LOG] ERROR [/ASC]: stderr={proc.stderr}")
            return jsonify({
                "error": "ASC failed",
                "returncode": proc.returncode,
                "stdout": proc.stdout,
                "stderr": proc.stderr,
            }), 500

        zip_base = (DL_DIR / out_name).resolve()
        zip_path = Path(shutil.make_archive(str(zip_base), "zip", root_dir=str(out_dir)))
        if DL_DIR not in zip_path.parents:
            return jsonify({"error": "forbidden zip path"}), 403

        zip_key = f"{out_name}.zip"
        log_event(f"[LOG] SUCCESS [/ASC]: zipped -> {zip_path}")
        return jsonify({
            "result": zip_key,
            zip_key: zip_path.as_posix(),
            "dir": out_dir.as_posix(),
            "stdout": proc.stdout,
        }), 200
    except Exception as e:
        log_event(f"[LOG] ERROR [/ASC]: {str(e)}")
        return jsonify({"error": "ASC execution failed", "details": str(e)}), 500



import json
import os
import re
import shlex
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from flask import Blueprint, jsonify, request

EMCC_JOBS: dict[str, dict] = {}
EMCC_JOBS_LOCK = threading.Lock()


def _set_job(job_id: str, **patch) -> dict:
    with EMCC_JOBS_LOCK:
        cur = EMCC_JOBS.get(job_id, {})
        cur.update(patch)
        EMCC_JOBS[job_id] = cur
        return dict(cur)


def _run_emcc_job(job_id: str, option: str) -> None:
    started = time.time()
    _set_job(job_id, status="running", started_at=started)
    log_event(f"[LOG] JOB [{job_id}]: status=running op={option}")

    try:
        tokens = shlex.split(option, posix=False)
        raw_hash = tokens[0].strip('"').strip("'")
        if not re.fullmatch(r"[0-9a-fA-F]{8,64}", raw_hash):
            _set_job(job_id, status="failed", error="invalid hash token", elapsed_sec=round(time.time() - started, 2))
            log_event(f"[LOG] JOB [{job_id}]: status=failed reason=invalid_hash")
            return

        digest = raw_hash.lower()
        index = load_index()
        meta = index.get(digest)
        if not meta:
            _set_job(job_id, status="failed", error="hash not found in up", hash=digest, elapsed_sec=round(time.time() - started, 2))
            log_event(f"[LOG] JOB [{job_id}]: status=failed reason=hash_not_found")
            return

        input_path = (UP_DIR / meta["stored_name"]).resolve()
        if not input_path.is_file():
            _set_job(job_id, status="failed", error="stored file missing", hash=digest, elapsed_sec=round(time.time() - started, 2))
            log_event(f"[LOG] JOB [{job_id}]: status=failed reason=file_missing")
            return

        out_name = "out.wasm"
        extra_args: list[str] = []
        i = 1
        while i < len(tokens):
            tok = tokens[i]
            if tok == "-o" and i + 1 < len(tokens):
                out_name = os.path.basename(tokens[i + 1].strip('"').strip("'")) or "out.wasm"
                i += 2
                continue
            extra_args.append(tok)
            i += 1

        stem = Path(out_name).stem or "out"
        bundle_name = f"{stem}_{job_id[:8]}_bundle"
        out_dir = (DL_DIR / bundle_name).resolve()
        if DL_DIR not in out_dir.parents and out_dir != DL_DIR:
            _set_job(job_id, status="failed", error="forbidden output path", elapsed_sec=round(time.time() - started, 2))
            return

        if out_dir.exists():
            shutil.rmtree(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)

        target_out = (out_dir / out_name).resolve()
        if out_dir not in target_out.parents:
            _set_job(job_id, status="failed", error="forbidden target output path", elapsed_sec=round(time.time() - started, 2))
            return

        cmd = [EMCC_BIN, str(input_path), *extra_args, "-o", str(target_out)]
        log_event(f"[LOG] JOB [{job_id}]: cmd={cmd}")

        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            timeout=900,
        )
        elapsed = round(time.time() - started, 2)
        log_event(f"[LOG] JOB [{job_id}]: returncode={proc.returncode} elapsed_sec={elapsed}")

        if proc.returncode != 0:
            _set_job(
                job_id,
                status="failed",
                returncode=proc.returncode,
                stdout=proc.stdout,
                stderr=proc.stderr,
                elapsed_sec=elapsed,
            )
            log_event(f"[LOG] JOB [{job_id}]: status=failed stderr={proc.stderr}")
            return

        zip_base = (DL_DIR / bundle_name).resolve()
        zip_path = Path(shutil.make_archive(str(zip_base), "zip", root_dir=str(out_dir)))
        if DL_DIR not in zip_path.parents:
            _set_job(job_id, status="failed", error="forbidden zip path", elapsed_sec=elapsed)
            return

        zip_key = f"{bundle_name}.zip"
        artifacts = sorted(p.relative_to(out_dir).as_posix() for p in out_dir.rglob("*") if p.is_file())
        _set_job(
            job_id,
            status="done",
            result=zip_key,
            zip_path=zip_path.as_posix(),
            dir=out_dir.as_posix(),
            files=artifacts,
            stdout=proc.stdout,
            stderr=proc.stderr,
            elapsed_sec=elapsed,
        )
        log_event(f"[LOG] JOB [{job_id}]: status=done zip={zip_path} elapsed_sec={elapsed}")
    except subprocess.TimeoutExpired:
        elapsed = round(time.time() - started, 2)
        _set_job(job_id, status="failed", error="emcc timeout", elapsed_sec=elapsed)
        log_event(f"[LOG] JOB [{job_id}]: status=failed reason=timeout elapsed_sec={elapsed}")
    except Exception as e:
        elapsed = round(time.time() - started, 2)
        _set_job(job_id, status="failed", error="emcc execution failed", details=str(e), elapsed_sec=elapsed)
        log_event(f"[LOG] JOB [{job_id}]: status=failed err={e}")


@asc_emcc_bp.route("/emcc/start", methods=["GET", "POST"])
def start_emcc_job():
    option = (request.args.get("op") or (request.get_json(silent=True) or {}).get("op") or "").strip()
    if not option:
        return jsonify({"error": "op is required"}), 400

    job_id = uuid.uuid4().hex[:12]
    job = _set_job(job_id, job_id=job_id, status="queued", op=option, created_at=time.time())
    log_event(f"[LOG] JOB [{job_id}]: status=queued")

    t = threading.Thread(target=_run_emcc_job, args=(job_id, option), daemon=True)
    t.start()
    return jsonify({"job_id": job_id, "status": job["status"]}), 202


@asc_emcc_bp.route("/emcc/status/<job_id>", methods=["GET"])
def get_emcc_job(job_id: str):
    with EMCC_JOBS_LOCK:
        job = EMCC_JOBS.get(job_id)
    if not job:
        return jsonify({"error": "job not found", "job_id": job_id}), 404
    return jsonify(job), 200






@app.route("/json", methods=["GET"])
def get_video_json():
    video_url = request.args.get("url")
    if not video_url:
        log_event("[LOG] ERROR [/json]: URLが指定されていません。")
        return jsonify({"error": "URL is required"}), 400

    log_event(f"[LOG] ACTION [/json]: 情報解析リクエストを受信。 URL: {video_url}")
    try:
        log_event("[LOG] ACTION [/json]: yt-dlp プロセスを起動します。")
        with open("log.txt", "w", encoding="utf-8") as f_log:
            subprocess.run(["yt-dlp", "--remote-components", "ejs:github", "-j", video_url], stdout=f_log, check=True)

        log_event("[LOG] ACTION [/json]: log.py を起動します。")
        with open("log2.json", "w", encoding="utf-8") as f_log:
            subprocess.run(["python", "log.py"], stdout=f_log, check=True)

        log_event("[LOG] SUCCESS [/json]: 解析完了。log2.json を送信します。")
        with open("log2.json", "r", encoding="utf-8") as f:
            result_data = json.load(f)
        return jsonify(result_data), 200
    except Exception as e:
        log_event(f"[LOG] ERROR [/json]: 処理失敗。詳細: {str(e)}")
        return jsonify({"error": "process failed", "details": str(e)}), 500


@app.route("/json2", methods=["GET"])
def get_video_json_2():
    video_url = request.args.get("url")
    if not video_url:
        log_event("[LOG] ERROR [/json2]: URLが指定されていません。")
        return jsonify({"error": "URL is required"}), 400

    log_event(f"[LOG] ACTION [/json2]: 情報解析リクエストを受信。 URL: {video_url}")
    try:
        proc = subprocess.run(["yt-dlp", "-j", video_url], capture_output=True, text=True, check=True)
        Path("log.txt").write_text(proc.stdout, encoding="utf-8")
        proc2 = subprocess.run(["python", "log.py"], capture_output=True, text=True, check=True)
        Path("log2.txt").write_text(proc2.stdout, encoding="utf-8")
        log_event("[LOG] SUCCESS [/json2]: 解析完了。")
        video_data = json.loads(proc.stdout)
        return jsonify(video_data), 200
    except subprocess.CalledProcessError as e:
        log_event(f"[LOG] ERROR [/json2]: yt-dlp 実行失敗。詳細: {e.stderr}")
        return jsonify({"error": "yt-dlp failed", "details": e.stderr}), 500


@app.route("/video", methods=["GET"])
def manage_video_task():
    video_url = request.args.get("url")
    task_id = request.args.get("id")

    if video_url:
        new_id = str(uuid.uuid4())
        video_path, log_path = get_task_paths(new_id)
        log_event(f"[LOG] ACTION [/video]: 新規ジョブを受信。タスクID [ {new_id} ] URL: {video_url}")

        with open(log_path, "w", encoding="utf-8") as f:
            f.write(f"[LOG] SYSTEM: タスク {new_id} のバックグラウンドジョブを開始します...\n")

        command = (
            f'echo [LOG] STEP1: yt-dlp ダウンロード開始... >> "{log_path}" && '
            f'yt-dlp -f "bv[ext=mp4]+ba[ext=m4a]/b[ext=mp4]" -o "{video_path}" "{video_url}" --embed-thumbnail -S vcodec:h264,res:720,acodec:m4a >> "{log_path}" 2>&1 && '
            f'echo [LOG] STEP2: yt-dlp 完了。 >> "{log_path}" && '
            f'echo [LOG] STEP3: すべてのプロセスが完了しました。 >> "{log_path}"'
        )
        subprocess.Popen(command, shell=True)
        log_event(f"[LOG] SUCCESS [/video]: タスク {new_id} を投入しました。")
        return jsonify({"status": "started", "task_id": new_id}), 200

    if task_id:
        _, log_path = get_task_paths(task_id)
        if not os.path.exists(log_path):
            return jsonify({"status": "not_found", "log": "Task not found."}), 404

        with open(log_path, "r", encoding="utf-8", errors="replace") as f:
            log_content = f.read()

        if "STEP3: すべてのプロセスが完了しました。" in log_content:
            status = "complete"
        elif "STEP2: yt-dlp 完了。" in log_content:
            status = "processing"
        else:
            status = "downloading"

        return jsonify({"status": status, "task_id": task_id, "log": log_content}), 200

    return jsonify({"error": "Either 'url' or 'id' parameter is required"}), 400


@app.route("/watch", methods=["GET"])
def watch_video():
    task_id = request.args.get("id")
    if not task_id:
        log_event("[LOG] ERROR [/watch]: タスクIDが指定されていません。")
        return jsonify({"error": "Task 'id' is required"}), 400

    video_path, _ = get_task_paths(task_id)
    log_event(f"[LOG] ACTION [/watch]: タスク [ {task_id} ] の動画配信リクエストを受信。")
    if os.path.exists(video_path):
        log_event(f"[LOG] SUCCESS [/watch]: 動画実体を発見。")
        return send_file(video_path, mimetype="video/mp4")

    log_event(f"[LOG] ERROR [/watch]: 動画ファイルが見つかりません。")
    return jsonify({"error": "Video file not found."}), 404


@app.route("/remove", methods=["GET"])
def remove_all_files():
    log_event("[LOG] ACTION [/remove]: クリーンアップ命令を受信。")
    deleted_files = []
    for fpath in glob.glob(os.path.join(TMP_DIR, "*")):
        try:
            os.remove(fpath)
            deleted_files.append(fpath)
        except Exception as e:
            log_event(f"[LOG] WARNING [/remove]: {fpath} 削除失敗: {str(e)}")

    log_event(f"[LOG] SUCCESS [/remove]: 削除完了 {len(deleted_files)} 件")
    return jsonify({
        "success": True,
        "message": "All task videos and logs have been wiped out.",
        "deleted_count": len(deleted_files),
        "deleted_list": deleted_files,
    }), 200


@app.get("/health")
def health():
    log_event("GET /health")
    return jsonify({"status": "ok", "node": "lenovo"})


@app.get("/obj")
def obj_file():
    target = BASE / "cube.obj"
    if not target.exists():
        log_event("GET /obj -> 404")
        return jsonify({"error": "cube.obj not found"}), 404
    log_event("GET /obj -> 200")
    return send_file(target, as_attachment=True)


@app.post("/ask")
def ask():
    data = request.get_json(force=True) or {}
    prompt = (
        data.get("prompt")
        or data.get("question")
        or data.get("message")
        or data.get("query")
        or "Say hello in one line."
    )
    model = data.get("model", "qwen2.5-coder:3b")
    payload = json.dumps({"model": model, "prompt": prompt, "stream": False}).encode("utf-8")
    req = urllib.request.Request(
        "http://127.0.0.1:11434/api/generate",
        data=payload,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        raw = json.loads(resp.read().decode("utf-8"))
    log_event(f"POST /ask model={model} eval_count={raw.get('eval_count')}")
    return jsonify({"model": model, "response": raw.get("response", "")})


app.register_blueprint(asc_emcc_bp)

if __name__ == "__main__":
    log_event("[LOG] SYSTEM: ========================================================")
    log_event("[LOG] SYSTEM: Gemini programming隊 統合プロキシ 起動")
    log_event(f"[LOG] SYSTEM: UP_DIR={UP_DIR} DL_DIR={DL_DIR} EMCC_BIN={EMCC_BIN} ASC_BIN={ASC_BIN}")
    log_event("[LOG] SYSTEM: ========================================================")
    app.run(host="0.0.0.0", port=9080)
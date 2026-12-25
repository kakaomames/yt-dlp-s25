import subprocess
import time
import os
import re
import json
import base64
import urllib.request
import urllib.error

# 設定
USER = "kakaomames"
REPO = "yt-dlp-s25"
LOCAL_FILES = {
    "urls.json": "urls.json",
    "url.json": "url.json",
    "syp.sh": "syp.sh",
    "syp.py": "syp.py",
    "win2.py": "win2.py",
    "win3.py": "win3.py",
    "server.py": "server.py",
    "log2.json": "log2.json",
}
TUNNEL_LOG = "tunnel_output.log"
SERVER_LOG = "server.log"
RESTART_INTERVAL = 600  # 10分 (600秒)

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\r")
TUNNEL_EVENT_RE = re.compile(r"tunneled with tls termination,\s*(https://[^\s]+)")
FALLBACK_URL_RE = re.compile(r"https://[a-zA-Z0-9.-]+\.lhr\.life")
IGNORE_HOSTS = {"admin.localhost.run", "www.localhost.run", "localhost.run"}


def log_msg(message):
    current_time = time.strftime("%H:%M:%S")
    print(f"[{current_time}] {message}", flush=True)


def get_python_cmd():
    for cmd in ["python", "python3"]:
        res = subprocess.run(f"{cmd} --version", shell=True, capture_output=True, text=True)
        if res.returncode == 0:
            return cmd
    return "python"


def extract_tunnel_urls(log_content: str) -> list[str]:
    clean_log = ANSI_RE.sub("", log_content)
    clean_log = re.sub(r"\s+", " ", clean_log)
    found: list[str] = []

    for m in TUNNEL_EVENT_RE.finditer(clean_log):
        url = m.group(1).rstrip(".,);]")
        host = url.split("://", 1)[1].split("/", 1)[0].lower()
        if host not in IGNORE_HOSTS and url not in found:
            found.append(url)

    if found:
        return found

    for url in FALLBACK_URL_RE.findall(clean_log):
        url = url.rstrip(".,);]")
        host = url.split("://", 1)[1].split("/", 1)[0].lower()
        if host not in IGNORE_HOSTS and url not in found:
            found.append(url)

    return found


def kill_processes():
    log_msg("SYSTEM: サーバーとトンネルのゾンビプロセスを完全退治します！🔫👻")
    subprocess.run('taskkill /f /im python.exe /fi "WINDOWTITLE eq *server.py*"', shell=True, capture_output=True)
    subprocess.run("taskkill /f /im ssh.exe", shell=True, capture_output=True)
    subprocess.run("pkill -f server.py", shell=True, capture_output=True)
    subprocess.run('pkill -f "localhost.run"', shell=True, capture_output=True)


def get_token():
    try:
        script_dir = os.path.dirname(os.path.abspath(__file__))
    except Exception:
        script_dir = os.getcwd()

    candidates = [
        os.path.join(script_dir, "file.txt"),
        os.path.join(os.getcwd(), "file.txt"),
    ]
    for token_path in candidates:
        try:
            if os.path.exists(token_path):
                with open(token_path, "r", encoding="utf-8") as f:
                    token = f.read().strip()
                    if token:
                        log_msg(f"INFO: トークン読み込み成功 ({token_path}) 🔐")
                        return token
        except Exception as e:
            log_msg(f"WARN: トークン読み込み失敗 ({token_path}): {e} ⚠️")
    return ""


def github_put(token, target_path, local_file):
    if not os.path.exists(local_file):
        log_msg(f"WARN: ローカルファイル {local_file} が見つかりません。📭")
        return

    api_url = f"https://api.github.com/repos/{USER}/{REPO}/contents/{target_path}"
    headers_base = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "Python-TunnelSync",
    }

    sha = None
    req_get = urllib.request.Request(api_url, headers=headers_base)
    try:
        with urllib.request.urlopen(req_get, timeout=15) as res:
            data = json.loads(res.read().decode("utf-8"))
            sha = data.get("sha")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            log_msg(f"INFO: 新規ファイルとして作成します -> {target_path} 📄")
        else:
            body = e.read().decode("utf-8", errors="ignore")
            log_msg(f"WARN: SHA取得エラー ({target_path}) [HTTP {e.code}]: {body} ⚠️")
            return
    except Exception as e:
        log_msg(f"WARN: SHA取得通信エラー ({target_path}): {e} 🌐")
        return

    try:
        with open(local_file, "rb") as f:
            content_bytes = f.read()
        content_b64 = base64.b64encode(content_bytes).decode("utf-8")
    except Exception as e:
        log_msg(f"ERROR: ローカルファイル読み込み失敗 ({local_file}): {e} 💥")
        return

    payload = {
        "message": "VALUE_CHANGE: python上書き更新",
        "content": content_b64,
    }
    if sha:
        payload["sha"] = sha

    req_data = json.dumps(payload).encode("utf-8")
    req_put = urllib.request.Request(
        api_url,
        data=req_data,
        headers={**headers_base, "Content-Type": "application/json"},
        method="PUT",
    )

    try:
        with urllib.request.urlopen(req_put, timeout=20) as res:
            log_msg(f"SUCCESS: GitHubへの同期完了 -> {target_path} (HTTP {res.status}) 🎉")
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="ignore")
        log_msg(f"ERROR: GitHub同期失敗 ({target_path}) [HTTP {e.code}]: {err_body} ❌")
    except Exception as e:
        log_msg(f"ERROR: GitHub同期通信エラー ({target_path}): {e} 💥")


def main():
    log_msg("SYSTEM: 復活ミッション（Gemini programming隊・調査＆特攻ルート）を開始します！🚀🧭")
    python_cmd = get_python_cmd()
    log_msg(f"INFO: 使用するPythonコマンド -> {python_cmd} 🐍")

    while True:
        kill_processes()

        token = get_token()
        if not token:
            log_msg("ERROR: file.txt からGitHubトークンが取得できません！🔑❌")

        log_msg(f"ACTION: {python_cmd} server.py を裏側で起動中... 🖥️")
        server_log_file = open(SERVER_LOG, "w", encoding="utf-8", buffering=1)
        server_process = subprocess.Popen(
            [python_cmd, "-u", "server.py"],
            stdout=server_log_file,
            stderr=subprocess.STDOUT,
        )
        time.sleep(2)

        if server_process.poll() is not None:
            log_msg(f"ERROR: server.py がすぐ終了しました (コード: {server_process.returncode})。{SERVER_LOG} を確認してください！🛑")

        log_msg("ACTION: SSHを使って世界へのトンネルを開通します... 🌍🚇")
        tunnel_log_file = open(TUNNEL_LOG, "w", encoding="utf-8", buffering=1)
        tunnel_process = subprocess.Popen(
            [
                "ssh",
                "-T",
                "-o", "StrictHostKeyChecking=accept-new",
                "-o", "ServerAliveInterval=60",
                "-o", "ServerAliveCountMax=3",
                "-R", "80:127.0.0.1:9080",
                "nokey@localhost.run",
            ],
            stdout=tunnel_log_file,
            stderr=subprocess.STDOUT,
        )

        log_msg("==============================")
        log_msg("ACTION: トンネルのURL発行を常時監視しています（10分ごとに自動再起動します）... 👀📡")

        start_time = time.time()
        last_url = ""
        last_urls_snapshot = None
        seen_raw_lines = set()

        while True:
            if time.time() - start_time > RESTART_INTERVAL:
                log_msg("TIME: 10分経過したため、システムを安全に再起動します！⏰🔄")
                break

            tunnel_code = tunnel_process.poll()
            if tunnel_code is not None:
                log_msg(f"WARN: SSHトンネルが終了しました (終了コード: {tunnel_code})。{TUNNEL_LOG} を確認して再起動します... 🔌⚠️")
                break

            if os.path.exists(TUNNEL_LOG):
                try:
                    with open(TUNNEL_LOG, "r", encoding="utf-8", errors="ignore") as f:
                        log_content = f.read()

                    for line in ANSI_RE.sub("", log_content).splitlines():
                        clean_line = line.strip()
                        if clean_line and clean_line not in seen_raw_lines:
                            seen_raw_lines.add(clean_line)

                    urls = extract_tunnel_urls(log_content)
                    if urls != last_urls_snapshot:
                        prev_urls = last_urls_snapshot
                        last_urls_snapshot = list(urls)
                        log_msg(f"CHANGE: tunnel_urls {prev_urls} -> {urls} 📡")

                    if urls:
                        latest_url = urls[-1]
                        if latest_url != last_url:
                            log_msg(f"SUCCESS: 新しいプロキシURLを検知しました！ -> {latest_url} 🌟")
                            last_url = latest_url

                            json_data = json.dumps({"proxy_url": latest_url}, ensure_ascii=False)
                            with open("urls.json", "w", encoding="utf-8") as jf:
                                jf.write(json_data)
                            with open("url.json", "w", encoding="utf-8") as jf:
                                jf.write(json_data)

                            log_msg("ACTION: urls.json と url.json の値を更新しました。📝✅")

                            if token:
                                for target_path, local_file in LOCAL_FILES.items():
                                    github_put(token, target_path, local_file)
                                log_msg("SUCCESS: GitHubへの同期処理が完了しました！🚀📦")
                            else:
                                log_msg("WARN: トークンが無いためGitHub同期をスキップしました。🔑⚠️")
                except Exception as e:
                    log_msg(f"ERROR: ログ監視中に例外が発生しました: {e} 💥")

            time.sleep(1)

        log_msg("ACTION: 子プロセスを停止して次のループへ進みます... 🛑🔁")
        try:
            server_process.terminate()
            server_process.wait(timeout=5)
        except Exception:
            server_process.kill()

        try:
            tunnel_process.terminate()
            tunnel_process.wait(timeout=5)
        except Exception:
            tunnel_process.kill()

        try:
            server_log_file.close()
        except Exception:
            pass

        try:
            tunnel_log_file.close()
        except Exception:
            pass

        time.sleep(2)


if __name__ == "__main__":
    main()
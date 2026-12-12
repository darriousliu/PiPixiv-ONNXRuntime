"""对 5 个精简 ONNX Runtime Maven 制品生成签名与校验和，打包并发布到 Maven Central Portal。"""

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from sdk import (
    ARTIFACTS,
    GROUP_ID,
    VERSION,
    artifact_filenames,
    verify_all,
    verify_maven_artifact,
)

UPLOAD_URL = "https://central.sonatype.com/api/v1/publisher/upload"
STATUS_URL = "https://central.sonatype.com/api/v1/publisher/status"


def _require_env(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise ValueError(f"缺少必需的环境变量: {name}")
    return value


def _decode_pgp_key(raw_key):
    text = raw_key.strip()
    if "BEGIN PGP PRIVATE KEY" in text:
        return (text + "\n").encode("utf-8")
    return base64.b64decode(text)


def _setup_gpg(gnupg_home, raw_key):
    gnupg_home.mkdir(parents=True, exist_ok=True)
    os.chmod(gnupg_home, 0o700)
    env = dict(os.environ, GNUPGHOME=str(gnupg_home))
    subprocess.run(
        ["gpg", "--batch", "--import"],
        input=_decode_pgp_key(raw_key),
        env=env,
        check=True,
    )
    return env


def _gpg_sign_and_verify(file_path, asc_path, key_id, passphrase, gpg_env):
    subprocess.run(
        [
            "gpg",
            "--batch",
            "--yes",
            "--pinentry-mode",
            "loopback",
            "--passphrase-fd",
            "0",
            "--local-user",
            key_id,
            "--armor",
            "--detach-sign",
            "--output",
            str(asc_path),
            str(file_path),
        ],
        input=(passphrase + "\n").encode("utf-8"),
        env=gpg_env,
        check=True,
    )
    subprocess.run(
        ["gpg", "--batch", "--verify", str(asc_path), str(file_path)],
        env=gpg_env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
    )


def build_bundle(folder, bundle_path, artifact_ids, sign):
    """构建符合 Sonatype Central Portal 目录布局的发布包 ZIP。"""
    group_prefix = "/".join(GROUP_ID.split("."))

    with tempfile.TemporaryDirectory(prefix="pipixiv-ort-central-") as tmp:
        tmp_dir = Path(tmp)
        gpg_env = None
        key_id = ""
        passphrase = ""
        if sign:
            raw_key = _require_env("SIGNING_KEY")
            key_id = _require_env("SIGNING_KEY_ID")
            passphrase = _require_env("SIGNING_KEY_PASSWORD")
            gpg_env = _setup_gpg(tmp_dir / "gnupg", raw_key)

        entries = {}
        for artifact_id in artifact_ids:
            names = artifact_filenames(artifact_id)
            prefix = f"{group_prefix}/{artifact_id}/{VERSION}"
            for key in ("main", "sources", "javadoc", "pom"):
                filename = names[key]
                src_file = folder / filename
                data = src_file.read_bytes()
                entries[f"{prefix}/{filename}"] = data
                entries[f"{prefix}/{filename}.md5"] = hashlib.md5(data).hexdigest().encode("ascii")
                entries[f"{prefix}/{filename}.sha1"] = hashlib.sha1(data).hexdigest().encode("ascii")
                if sign:
                    asc_file = tmp_dir / f"{filename}.asc"
                    _gpg_sign_and_verify(src_file, asc_file, key_id, passphrase, gpg_env)
                    entries[f"{prefix}/{filename}.asc"] = asc_file.read_bytes()

        bundle_path.parent.mkdir(parents=True, exist_ok=True)
        with ZipFile(bundle_path, "w") as archive:
            for entry_name in sorted(entries):
                info = ZipInfo(entry_name)
                info.compress_type = ZIP_DEFLATED
                info.external_attr = 0o644 << 16
                archive.writestr(info, entries[entry_name], compress_type=ZIP_DEFLATED)

        with ZipFile(bundle_path) as archive:
            if archive.testzip() is not None:
                raise ValueError(f"发布包 CRC 校验失败: {bundle_path}")

    return len(entries)


def _auth_header(username, password):
    token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
    return f"Bearer {token}"


def _encode_multipart_bundle(bundle_path):
    boundary = f"----PiPixivORT{uuid.uuid4().hex}"
    filename = f"pipixiv-onnxruntime-{VERSION}-bundle.zip"
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="bundle"; filename="{filename}"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    ).encode("utf-8")
    tail = f"\r\n--{boundary}--\r\n".encode("utf-8")
    body = head + bundle_path.read_bytes() + tail
    return body, f"multipart/form-data; boundary={boundary}"


def _request(url, method, headers, data=None):
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Central Portal 请求失败 (HTTP {exc.code}): {detail}") from exc


def upload_and_wait(bundle_path, publishing_type, timeout_seconds):
    username = _require_env("MAVEN_CENTRAL_USERNAME")
    password = _require_env("MAVEN_CENTRAL_PASSWORD")
    auth = _auth_header(username, password)

    query = urllib.parse.urlencode(
        {
            "publishingType": publishing_type,
            "name": f"pipixiv-onnxruntime-{VERSION}",
        }
    )
    body, content_type = _encode_multipart_bundle(bundle_path)
    status, resp_text = _request(
        f"{UPLOAD_URL}?{query}",
        method="POST",
        headers={
            "Authorization": auth,
            "Content-Type": content_type,
            "Content-Length": str(len(body)),
        },
        data=body,
    )
    if status not in (200, 201):
        raise RuntimeError(f"上传返回非预期状态码 {status}: {resp_text}")
    deployment_id = resp_text.strip()
    print(f"已上传至 Maven Central Portal，deploymentId={deployment_id}")

    target_states = {"PUBLISHED"} if publishing_type == "AUTOMATIC" else {"VALIDATED", "PUBLISHED"}
    deadline = time.monotonic() + timeout_seconds
    status_query = urllib.parse.urlencode({"id": deployment_id})
    while True:
        _, status_text = _request(
            f"{STATUS_URL}?{status_query}",
            method="POST",
            headers={"Authorization": auth},
            data=b"",
        )
        payload = json.loads(status_text)
        state = payload.get("deploymentState", "UNKNOWN")
        print(f"部署状态 [{deployment_id}]: {state}")
        if state in target_states:
            return deployment_id, state
        if state == "FAILED":
            raise RuntimeError(f"Maven Central Portal 校验或发布失败:\n{json.dumps(payload, indent=2, ensure_ascii=False)}")
        if time.monotonic() >= deadline:
            raise TimeoutError(f"等待部署 {deployment_id} 超时，最后状态: {state}")
        time.sleep(10)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="包含已验证 Maven 制品的目录")
    parser.add_argument(
        "--publishing-type",
        choices=["AUTOMATIC", "USER_MANAGED"],
        default="AUTOMATIC",
        help="Central Portal 发布模式（默认 AUTOMATIC）",
    )
    parser.add_argument(
        "--dry-run",
        type=Path,
        default=None,
        help="仅在本地生成 bundle ZIP 并校验，不执行网络上传（无需凭据）",
    )
    parser.add_argument(
        "--allow-partial",
        action="store_true",
        help="仅用于 --dry-run：允许打包目录中已存在的部分坐标",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=900,
        help="轮询 Central Portal 发布状态的超时秒数（默认 900）",
    )
    args = parser.parse_args()

    folder = args.folder.resolve()
    if args.allow_partial and args.dry_run is None:
        parser.error("--allow-partial 只能与 --dry-run 同时使用")

    if args.allow_partial:
        artifact_ids = [
            aid for aid in ARTIFACTS if (folder / artifact_filenames(aid)["pom"]).is_file()
        ]
        if not artifact_ids:
            raise ValueError(f"在 {folder} 中未找到任何 Maven 制品")
        for aid in artifact_ids:
            verify_maven_artifact(aid, folder)
    else:
        verify_all(folder, write_manifest=False)
        artifact_ids = list(ARTIFACTS.keys())

    if args.dry_run is not None:
        has_signing = all(os.environ.get(k, "").strip() for k in ("SIGNING_KEY", "SIGNING_KEY_ID", "SIGNING_KEY_PASSWORD"))
        bundle_path = args.dry_run.resolve()
        entry_count = build_bundle(folder, bundle_path, artifact_ids, sign=has_signing)
        sign_note = "已含 GPG 签名" if has_signing else "未配置签名密钥，已跳过 .asc"
        print(f"Dry-run bundle 已生成: {bundle_path} ({bundle_path.stat().st_size} bytes, {entry_count} entries, {sign_note})")
        return

    with tempfile.TemporaryDirectory(prefix="pipixiv-ort-upload-") as tmp:
        bundle_path = Path(tmp) / f"pipixiv-onnxruntime-{VERSION}-bundle.zip"
        entry_count = build_bundle(folder, bundle_path, artifact_ids, sign=True)
        print(f"已生成签名发布包: {bundle_path.name} ({bundle_path.stat().st_size} bytes, {entry_count} entries)")
        deployment_id, state = upload_and_wait(bundle_path, args.publishing_type, args.timeout)
        print(f"发布完成: deploymentId={deployment_id}, state={state}")


if __name__ == "__main__":
    main()

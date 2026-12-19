"""Chinese self-hosted deployment manager. Standard library only; never sources .env."""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import io
import json
import os
import platform
import re
import shlex
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Sequence
from pathlib import Path
from typing import IO, Any, cast

CHANNEL = "https://dl.liaoji.gcdev.dev/server/deployment/stable.json"
OFFICIAL_CADDY = (
    "caddy:2.10.0-alpine@sha256:f43d8810c944e27e6f7ea80b165de11dbdab16cff15c8a80d83ae3e1a109a35d"
)
TRUSTED_PUBLIC_KEYS: tuple[str, str] = (
    "kgc+J7yPD7HEWLQOOXD0oRy31ahsEDPGQPM+I9r+9VM=",
    "uxhH4JVI7eoJ6gGJ6dsvXEytuxohm8C6FQnELf4viF8=",
)
MAX_MANIFEST_LIFETIME_SECONDS = 90 * 86_400
BUNDLE_FILES = {
    "compose.yaml",
    "Caddyfile",
    ".env.example",
    "README.md",
    "initialize-api-data.sh",
    "install.sh",
    "liaoji-install.sh",
    "images.json",
    "host_updater.py",
    "liaoji-updater.path",
    "liaoji-updater.service",
    "liaoji-updater.timer",
}
MAX_BUNDLE = 2 * 1024 * 1024
IMAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]*@sha256:[0-9a-f]{64}")
_PROBE_TIMEOUT_SECONDS = 30
_COMMAND_TIMEOUT_SECONDS = 600

# Pure-stdlib RFC 8032 Ed25519 verifier for zero-dependency deployment verification.
_ED_P = 2**255 - 19
_ED_L = 2**252 + 27742317777372353535851937790883648493
_ED_D = (-121665 * pow(121666, -1, _ED_P)) % _ED_P
_ED_I = pow(2, (_ED_P - 1) // 4, _ED_P)
_ED_BY = (4 * pow(5, -1, _ED_P)) % _ED_P


def _ed_recover_x(y: int, sign: int) -> int | None:
    if y >= _ED_P:
        return None
    y2 = (y * y) % _ED_P
    u = (y2 - 1) % _ED_P
    v = (_ED_D * y2 + 1) % _ED_P
    x2 = (u * pow(v, -1, _ED_P)) % _ED_P
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_ED_P + 3) // 8, _ED_P)
    if (x * x - x2) % _ED_P != 0:
        x = (x * _ED_I) % _ED_P
        if (x * x - x2) % _ED_P != 0:
            return None
    if (x & 1) != sign:
        x = _ED_P - x
    return x


_ED_BX = _ed_recover_x(_ED_BY, 0)
assert _ED_BX is not None
_ED_B = (_ED_BX, _ED_BY, 1, (_ED_BX * _ED_BY) % _ED_P)


def _ed_point_add(
    p1: tuple[int, int, int, int],
    p2: tuple[int, int, int, int],
) -> tuple[int, int, int, int]:
    x1, y1, z1, t1 = p1
    x2, y2, z2, t2 = p2
    a = ((y1 - x1) * (y2 - x2)) % _ED_P
    b = ((y1 + x1) * (y2 + x2)) % _ED_P
    c = (2 * _ED_D * t1 * t2) % _ED_P
    d = (2 * z1 * z2) % _ED_P
    e = (b - a) % _ED_P
    f = (d - c) % _ED_P
    g = (d + c) % _ED_P
    h = (b + a) % _ED_P
    return (e * f) % _ED_P, (g * h) % _ED_P, (f * g) % _ED_P, (e * h) % _ED_P


def _ed_point_mul(scalar: int, point: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    acc = (0, 1, 1, 0)
    addend = point
    k = scalar
    while k > 0:
        if k & 1:
            acc = _ed_point_add(acc, addend)
        addend = _ed_point_add(addend, addend)
        k >>= 1
    return acc


def _ed_point_equal(p1: tuple[int, int, int, int], p2: tuple[int, int, int, int]) -> bool:
    x1, y1, z1, _ = p1
    x2, y2, z2, _ = p2
    return (x1 * z2 - x2 * z1) % _ED_P == 0 and (y1 * z2 - y2 * z1) % _ED_P == 0


def _ed_decode_point(raw: bytes) -> tuple[int, int, int, int] | None:
    if len(raw) != 32:
        return None
    y = int.from_bytes(raw, "little")
    sign = (y >> 255) & 1
    y &= (1 << 255) - 1
    x = _ed_recover_x(y, sign)
    if x is None:
        return None
    return x, y, 1, (x * y) % _ED_P


def verify_ed25519_stdlib(public_key: bytes, message: bytes, signature: bytes) -> bool:
    if len(public_key) != 32 or len(signature) != 64:
        return False
    a_point = _ed_decode_point(public_key)
    r_point = _ed_decode_point(signature[:32])
    if a_point is None or r_point is None:
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= _ED_L:
        return False
    h = int.from_bytes(hashlib.sha512(signature[:32] + public_key + message).digest(), "little") % _ED_L
    lhs = _ed_point_mul(s, _ED_B)
    rhs = _ed_point_add(r_point, _ed_point_mul(h, a_point))
    return _ed_point_equal(lhs, rhs)


class InstallError(RuntimeError):
    """A user-readable failure. Never contains credentials or application logs."""


def _probe_subprocess_bytes(command: list[str]) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(command, capture_output=True, timeout=_PROBE_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        raise InstallError("检测系统 Docker/运行环境超时，请检查 Docker 服务状态后重试。") from None


def _probe_subprocess_text(command: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            command, capture_output=True, text=True, timeout=_PROBE_TIMEOUT_SECONDS
        )
    except subprocess.TimeoutExpired:
        raise InstallError("检测系统 Docker/运行环境超时，请检查 Docker 服务状态后重试。") from None


def checked_site(value: str) -> str:
    value = value.strip().lower()
    labels = value.split(".")
    if (
        len(value) > 253
        or len(labels) < 2
        or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", item) for item in labels)
    ):
        raise InstallError(
            "网站域名格式不正确。请填完整域名，例如 liaoji.example.com，不含 https://、路径或端口。"
        )
    return value


def port(value: str | int) -> int:
    try:
        result = int(value)
    except (ValueError, TypeError):
        raise InstallError("端口必须是 1–65535 的整数。") from None
    if not 1 <= result <= 65535:
        raise InstallError("端口必须是 1–65535 的整数。")
    return result


def site_origin(site: str, https_port: str | int) -> str:
    host, number = checked_site(site), port(https_port)
    return "https://" + host + ("" if number == 443 else ":" + str(number))


def load_env(path: Path) -> dict[str, str]:
    if path.is_symlink():
        raise InstallError("配置文件是链接，停止操作并保留现状。")
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        key, sep, value = text.partition("=")
        if not sep or not re.fullmatch(r"[A-Z][A-Z0-9_]*", key) or key in values:
            raise InstallError(".env 格式不正确或含重复项，请保留文件并按手册修复。")
        if not (
            key.startswith("CHAT_ARCHIVE_")
            or key
            in {
                "SERVER_IMAGE",
                "DATA_INIT_IMAGE",
                "CADDY_IMAGE",
                "COMPOSE_PROJECT_NAME",
            }
        ):
            raise InstallError(".env 含非部署配置变量，停止以避免影响系统命令环境。")
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if any(c in value for c in ("$", "`", "\x00", "\n", "\r")):
            raise InstallError(".env 仅接受配置值，不执行命令或变量展开。")
        values[key] = value
    return values


def configured_site(values: dict[str, str]) -> str:
    return values.get("CHAT_ARCHIVE_SITE") or "archive." + values.get("CHAT_ARCHIVE_DOMAIN", "")


def merge_config(old: dict[str, str], supplied: dict[str, object]) -> dict[str, str]:
    pairs = {
        "site": configured_site(old),
        "email": old.get("CHAT_ARCHIVE_ACME_EMAIL"),
        "server_image": old.get("SERVER_IMAGE"),
        "data_init_image": old.get("DATA_INIT_IMAGE"),
        "https_port": old.get("CHAT_ARCHIVE_HTTPS_PORT", "8443"),
        "http_port": old.get("CHAT_ARCHIVE_HTTP_PORT", "80"),
        "api_port": old.get("CHAT_ARCHIVE_API_PORT", "8080"),
    }
    for key, value in supplied.items():
        if value is not None and str(value) != str(pairs[key]):
            raise InstallError(
                "已有配置已保留，未用新参数覆盖。相同参数可重试；修改网站/端口请运行 --configure。"
            )
    return old.copy()


def valid_url(value: str) -> urllib.parse.SplitResult:
    try:
        parsed = urllib.parse.urlsplit(value)
        _ = parsed.port
    except ValueError:
        raise InstallError("HTTPS 地址格式或端口不正确。") from None
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise InstallError("下载地址必须为不含账号、查询参数的 HTTPS 地址。")
    return parsed


def _semver_key(value: str) -> tuple[tuple[int, int, int], int, tuple[tuple[int, int | str], ...]]:
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:-([A-Za-z0-9.-]+))?", value)
    if match is None:
        raise ValueError("invalid version")
    prerelease = match[4]
    parts: list[tuple[int, int | str]] = []
    if prerelease:
        for item in prerelease.split("."):
            parts.append((0, int(item)) if item.isdigit() else (1, item))
    return (int(match[1]), int(match[2]), int(match[3])), int(prerelease is None), tuple(parts)


def validate_release(
    value: object,
    channel: str,
    *,
    require_signature: bool = True,
    public_keys: Sequence[str] | None = None,
    previous: dict[str, Any] | None = None,
    now: int | None = None,
) -> dict[str, Any]:
    try:
        if not isinstance(value, dict):
            raise ValueError()
        release = cast(dict[str, Any], value)
        if release["schema"] != "chat-archive.server-deployment.v1":
            raise ValueError()
        raw_channel = release.get("channel")
        if raw_channel is not None:
            if not isinstance(raw_channel, str) or raw_channel not in {"stable", "preview"}:
                raise ValueError()
            channel_path = urllib.parse.urlsplit(channel).path.rstrip("/")
            if channel_path.endswith("/stable.json") and raw_channel != "stable":
                raise ValueError()
            if channel_path.endswith("/preview.json") and raw_channel != "preview":
                raise ValueError()
        if release["platform"] != "linux/amd64" or not re.fullmatch(
            r"\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?", str(release["version"])
        ):
            raise ValueError()
        raw_images = release["images"]
        if not isinstance(raw_images, dict):
            raise ValueError()
        images = cast(dict[str, Any], raw_images)
        if set(images) != {"runtime", "data-init", "caddy"} or not all(
            isinstance(v, str) and IMAGE.fullmatch(v) for v in images.values()
        ):
            raise ValueError()
        raw_bundle = release["bundle"]
        if not isinstance(raw_bundle, dict):
            raise ValueError()
        bundle = cast(dict[str, Any], raw_bundle)
        source, target = valid_url(channel), valid_url(str(bundle["url"]))
        if (source.hostname, source.port) != (target.hostname, target.port):
            raise ValueError()
        if (
            type(bundle["size"]) is not int
            or not 1 <= bundle["size"] <= MAX_BUNDLE
            or not isinstance(bundle["sha256"], str)
            or not re.fullmatch(r"[a-f0-9]{64}", bundle["sha256"])
        ):
            raise ValueError()
    except (KeyError, ValueError, TypeError):
        raise InstallError("部署清单不完整、不匹配本平台或引用可变镜像，停止安装。") from None

    has_signature = "signature" in release
    if not has_signature:
        if require_signature:
            raise InstallError("部署清单缺少官方 Ed25519 签名，已停止操作；旧版离线兼容请显式使用 --allow-unsigned-legacy。")
        return release

    sig_raw = release.get("signature")
    revision = release.get("manifest_revision")
    published_at = release.get("published_at")
    expires_at = release.get("expires_at")
    if (
        not isinstance(sig_raw, str)
        or type(revision) is not int
        or revision < 1
        or type(published_at) is not int
        or published_at < 1
        or type(expires_at) is not int
        or not published_at < expires_at <= published_at + MAX_MANIFEST_LIFETIME_SECONDS
    ):
        raise InstallError("部署清单签名元数据不完整或超出有效期，已停止操作。")

    raw_keys = TRUSTED_PUBLIC_KEYS if public_keys is None else public_keys
    try:
        signature = base64.b64decode(sig_raw.encode("ascii"), validate=True)
        decoded_keys = [base64.b64decode(k.encode("ascii"), validate=True) for k in raw_keys]
    except (UnicodeError, binascii.Error):
        raise InstallError("部署清单签名格式无效，已停止操作。") from None
    if len(signature) != 64 or not decoded_keys:
        raise InstallError("部署清单签名无效，已停止操作。")

    canonical = json.dumps(
        {k: v for k, v in release.items() if k not in {"signature", "source_manifest_url"}},
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("ascii")
    if not any(verify_ed25519_stdlib(key, canonical, signature) for key in decoded_keys):
        raise InstallError("部署清单 Ed25519 签名校验失败，疑似被篡改，已停止操作。")

    current_time = int(time.time()) if now is None else now
    prev_pub = (
        int(previous["published_at"])
        if previous is not None and type(previous.get("published_at")) is int
        else 0
    )
    if current_time < max(prev_pub, published_at):
        raise InstallError("系统时间早于部署清单签发时间，请先校准服务器时钟后重试。")
    if current_time >= expires_at:
        raise InstallError("部署清单已过期，请稍后重试或联系维护者确认最新正式渠道。")
    if previous is not None and type(previous.get("manifest_revision")) is int:
        prev_rev = int(previous["manifest_revision"])
        prev_ver = str(previous.get("version", ""))
        if revision < prev_rev:
            raise InstallError("检测到旧版部署清单重放，已拒绝降级安装。")
        if prev_ver and _semver_key(str(release["version"])) < _semver_key(prev_ver):
            raise InstallError("检测到目标版本低于已记录高水位版本，已拒绝降级安装。")
    return release


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        raise InstallError("下载发生重定向，停止并请维护者核对正式地址。")


def fetch(url: str, maximum: int) -> bytes:
    valid_url(url)
    try:
        opener = urllib.request.build_opener(NoRedirect())
        with opener.open(
            urllib.request.Request(url, headers={"User-Agent": "Liaoji-Installer/1"}),
            timeout=30,
        ) as response:
            data = response.read(maximum + 1)
        if len(data) > maximum:
            raise InstallError("下载内容超过允许大小，停止安装。")
        return data
    except urllib.error.HTTPError as error:
        if error.code == 404:
            raise InstallError(
                "当前地址尚未发布部署包（404）。请使用维护者已交付的候选包或等待正式发行。"
            ) from None
        raise InstallError(
            f"下载失败（HTTP {error.code}），现有配置和数据已保留，可原样重试。"
        ) from None
    except urllib.error.URLError as error:
        if isinstance(error.reason, ssl.SSLCertVerificationError):
            raise InstallError(
                "HTTPS 证书不可信或与域名不匹配；请检查证书和系统时间，不要跳过校验。"
            ) from None
        raise InstallError(
            "无法通过 HTTPS 下载。请检查网络、DNS 和系统时间/证书，然后原样重试。"
        ) from None


def extract_bundle(
    data: bytes,
    root: Path,
    descriptor: dict[str, Any],
    images: dict[str, str] | None = None,
) -> None:
    if len(data) != descriptor["size"] or hashlib.sha256(data).hexdigest() != descriptor["sha256"]:
        raise InstallError("部署包大小或 SHA-256 不符，未写入文件。")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            rows = archive.infolist()
            names = [row.filename for row in rows]
            if set(names) != BUNDLE_FILES or len(names) != len(BUNDLE_FILES):
                raise ValueError()
            contents: dict[str, bytes] = {}
            for row in rows:
                if (
                    row.is_dir()
                    or stat.S_ISLNK(row.external_attr >> 16)
                    or row.file_size > 1024 * 1024
                ):
                    raise ValueError()
                contents[row.filename] = archive.read(row)
            raw_metadata: object = json.loads(contents["images.json"])
            if not isinstance(raw_metadata, dict):
                raise ValueError()
            metadata = cast(dict[str, Any], raw_metadata)
            raw_images = metadata.get("images")
            if (
                metadata.get("schema") != "chat-archive.deployment-images.v1"
                or not isinstance(raw_images, dict)
            ):
                raise ValueError()
            meta_images = cast(dict[str, Any], raw_images)
            if set(meta_images) != {"runtime", "data-init", "caddy"}:
                raise ValueError()
            if not all(isinstance(ref, str) and IMAGE.fullmatch(ref) for ref in meta_images.values()) or (
                images is not None and images != meta_images
            ):
                raise ValueError()
    except (zipfile.BadZipFile, ValueError, RuntimeError, KeyError, TypeError):
        raise InstallError("部署包文件清单或路径不合法，未写入文件。") from None
    for name in names:
        if (root / name).is_symlink():
            raise InstallError("部署目录含链接，保留现状并停止。")
    for name, payload in contents.items():
        (root / name).write_bytes(payload)


def docker_install_plan(system: dict[str, str], architecture: str) -> tuple[list[list[str]], str]:
    distro = system.get("ID", "")
    codename = system.get("UBUNTU_CODENAME") or system.get("VERSION_CODENAME", "")
    if (
        distro not in {"ubuntu", "debian"}
        or architecture != "amd64"
        or not re.fullmatch("[a-z0-9]+", codename)
    ):
        raise InstallError(
            "此系统暂不支持自动安装 Docker。请按 Docker 官方说明安装 Engine 与 Compose plugin 后重跑。"
        )
    source = (
        "Types: deb\nURIs: https://download.docker.com/linux/"
        + distro
        + "\nSuites: "
        + codename
        + "\nComponents: stable\nArchitectures: amd64\nSigned-By: /etc/apt/keyrings/liaoji-docker.asc\n"
    )
    return [
        ["apt-get", "update"],
        ["apt-get", "install", "-y", "ca-certificates", "curl"],
        ["apt-get", "update"],
        [
            "apt-get",
            "install",
            "-y",
            "docker-ce",
            "docker-ce-cli",
            "containerd.io",
            "docker-buildx-plugin",
            "docker-compose-plugin",
        ],
    ], source


def tty_input(message: str, default: str = "") -> str:
    try:
        with open("/dev/tty", "w", encoding="utf-8") as output:
            output.write(message + (f" [{default}]" if default else "") + "：")
            output.flush()
        with open("/dev/tty", encoding="utf-8") as console:
            value = console.readline()
            if not value:
                raise OSError()
            return value.strip() or default
    except OSError:
        raise InstallError(
            "没有交互终端，请显式提供 --site、--email 等参数；安装依赖另加 --install-dependencies。"
        ) from None


def can_prompt() -> bool:
    try:
        with open("/dev/tty") as console:
            return console.isatty()
    except OSError:
        return False


def select_action() -> str | None:
    """Select an existing operation before creating any deployment state."""
    print(
        "\n聊记 · 服务器安装助手\n"
        "  1. 安装 / 继续上次安装\n"
        "  2. 检查问题（不重启服务）\n"
        "  3. 重新显示网页入口\n"
        "  4. 修改域名或端口\n"
        "  5. 升级到最新版本（保留配置与数据）\n"
        "  6. 启用宿主机镜像自动更新助手（systemd，需管理员权限）\n"
        "  7. 停用宿主机镜像自动更新助手\n"
        "  0. 退出\n",
        flush=True,
    )
    actions = {
        "1": "install",
        "2": "diagnose",
        "3": "print_setup_link",
        "4": "configure",
        "5": "upgrade",
        "6": "enable_host_updater",
        "7": "disable_host_updater",
    }
    while True:
        choice = tty_input("请输入数字，首次安装选 1", "0")
        if choice == "0":
            print("已退出。")
            return None
        if choice in actions:
            return actions[choice]
        print("请输入 0–7 之间的数字。", flush=True)


class Installer:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        local = Path(args.bundle_dir)
        recognized_bundle = (local / "compose.yaml").is_file() and (
            getattr(args, "from_bundle", False)
            or Path(__file__).parent.absolute() == local.absolute()
        )
        self.root = (
            Path(args.install_dir)
            if args.install_dir
            else local
            if recognized_bundle
            else Path("/opt/liaoji-server")
        )
        self.root = self.root.absolute()
        if self.root.resolve() != self.root or self.root.is_symlink():
            raise InstallError("安装目录不能是链接，请选择独立真实目录。")
        self.project = ""
        self.env: dict[str, str] = {}
        self.lock = None

    def run(
        self,
        command: list[str],
        *,
        capture: bool = False,
        optional: bool = False,
        timeout: int = _COMMAND_TIMEOUT_SECONDS,
    ) -> str:
        if not capture and (self.root / "install.log").is_symlink():
            raise InstallError("安装日志路径是链接，未执行命令或修改目标文件。")
        try:
            result = subprocess.run(
                command,
                cwd=self.root,
                env=self.command_env(),
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            if not capture:
                with (self.root / "install.log").open("a", encoding="utf-8") as log:
                    log.write("[" + command[0] + "]\n<timed out>\n")
            if optional:
                return ""
            raise InstallError(
                "命令执行超时，现有配置/数据已保留。详细信息在安装目录 install.log；排除问题后原样重跑。"
            ) from None
        if not capture:
            with (self.root / "install.log").open("a", encoding="utf-8") as log:
                log.write("[" + command[0] + "]\n" + result.stdout + result.stderr + "\n")
        if result.returncode and not optional:
            if "pull" in command:
                raise InstallError(
                    "镜像拉取失败。请检查网络及镜像访问权限，排除后原样重跑；现有配置/数据已保留，详细输出在 install.log。"
                )
            raise InstallError(
                "命令执行失败，现有配置/数据已保留。详细信息在安装目录 install.log；排除问题后原样重跑。"
            )
        return result.stdout.strip() if result.returncode == 0 else ""

    def command_env(self) -> dict[str, str]:
        # Existing shell values must not silently override a private .env.
        result = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith("CHAT_ARCHIVE_")
            and k
            not in {
                "SERVER_IMAGE",
                "DATA_INIT_IMAGE",
                "CADDY_IMAGE",
                "COMPOSE_PROJECT_NAME",
                "COMPOSE_FILE",
                "COMPOSE_PROFILES",
            }
        }
        result.update(self.env)
        if self.project:
            result["COMPOSE_PROJECT_NAME"] = self.project
        return result

    def compose(
        self,
        *arguments: str,
        capture: bool = False,
        optional: bool = False,
        timeout: int = _COMMAND_TIMEOUT_SECONDS,
    ) -> str:
        files = ["-f", str(self.root / "compose.yaml")]
        if self.args.compose_override:
            files += ["-f", str(Path(self.args.compose_override).absolute())]
        return self.run(
            [
                "docker",
                "compose",
                "--project-name",
                self.project,
                "--env-file",
                str(self.root / ".env"),
                *files,
                *arguments,
            ],
            capture=capture,
            optional=optional,
            timeout=timeout,
        )

    def dependencies(self) -> None:
        docker = shutil.which("docker")
        if os.environ.get("DOCKER_HOST", "unix://").split(":", 1)[0] != "unix":
            raise InstallError(
                "此入口只部署到当前服务器，请先取消远程 DOCKER_HOST；未改动远程服务。"
            )
        ready = (
            docker
            and _probe_subprocess_bytes([docker, "compose", "version"]).returncode == 0
        )
        if not ready:
            approved = (
                self.args.install_dependencies
                or tty_input(
                    "需要安装 Docker Engine/Compose，会安装官方系统包。是否继续？输入 y 同意",
                    "n",
                ).lower()
                == "y"
            )
            if not approved:
                raise InstallError("尚未安装依赖，未修改系统。安装 Docker/Compose 后重跑即可。")
            self.args.install_dependencies = True
            if cast(Any, os).geteuid() != 0:
                raise InstallError("安装依赖需要管理员权限，请使用 sudo 重新运行安装入口。")
            system: dict[str, str] = {}
            for line in Path("/etc/os-release").read_text().splitlines():
                key, sep, value = line.partition("=")
                if sep:
                    system[key] = value.strip('"')
            commands, source = docker_install_plan(system, "amd64")
            if docker:
                raise InstallError(
                    "已有 Docker 但缺 Compose。为保留现有引擎，不自动替换；请安装 docker-compose-plugin 后重跑。"
                )
            conflicts = _probe_subprocess_text(
                [
                    "dpkg-query",
                    "-W",
                    "-f=${db:Status-Status}\n",
                    "docker.io",
                    "podman-docker",
                    "containerd",
                    "runc",
                ],
            )
            if "installed" in conflicts.stdout.splitlines():
                raise InstallError(
                    "发现现有容器运行时，未卸载或替换。请先按 Docker 官方兼容说明处理，再重跑。"
                )
            print("正在安装官方 Docker 软件包，请稍候……", flush=True)
            self.run(commands[0])
            self.run(commands[1])
            keyring = Path("/etc/apt/keyrings")
            keyring.mkdir(mode=0o755, exist_ok=True)
            keyfile = keyring / "liaoji-docker.asc"
            keyfile.write_bytes(
                fetch("https://download.docker.com/linux/" + system["ID"] + "/gpg", 65536)
            )
            keyfile.chmod(0o644)
            sourcefile = Path("/etc/apt/sources.list.d/liaoji-docker.sources")
            if sourcefile.exists() and sourcefile.read_text() != source:
                raise InstallError("同名软件源配置已存在且不同，未覆盖。请核对后重跑。")
            sourcefile.write_text(source)
            sourcefile.chmod(0o644)
            self.run(commands[2])
            self.run(commands[3])
        compose_version = _probe_subprocess_text(["docker", "compose", "version", "--short"])
        found_version = re.search(r"(\d+)\.(\d+)", compose_version.stdout)
        if (
            compose_version.returncode
            or found_version is None
            or tuple(map(int, found_version.groups())) < (2, 20)
        ):
            raise InstallError(
                "需要 Docker Compose plugin 2.20 或更新版本；请升级插件后重跑，不必替换现有引擎或数据。"
            )
        if _probe_subprocess_bytes(["docker", "info"]).returncode:
            if (
                self.args.install_dependencies
                and Path("/run/systemd/system").exists()
                and cast(Any, os).geteuid() == 0
            ):
                self.run(["systemctl", "enable", "--now", "docker"])
            if _probe_subprocess_bytes(["docker", "info"]).returncode:
                raise InstallError(
                    "无法连接 Docker 服务。检查服务是否启动和当前用户权限；现有配置未清空。"
                )
        endpoint = _probe_subprocess_text(
            ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"]
        )
        if endpoint.returncode or not endpoint.stdout.strip().startswith("unix://"):
            raise InstallError(
                "当前 Docker context 不是本机 Unix socket，请切回本机 context 后重跑。"
            )
        print("[通过] Docker、Compose 与服务连接", flush=True)

    @staticmethod
    def _read_images_json(images_file: Path) -> dict[str, str]:
        if images_file.is_symlink():
            raise InstallError("镜像清单不能是链接。")
        try:
            raw_doc: object = json.loads(images_file.read_text())
            if not isinstance(raw_doc, dict):
                raise ValueError()
            doc = cast(dict[str, Any], raw_doc)
            raw_images = doc["images"]
            if not isinstance(raw_images, dict):
                raise ValueError()
            images = cast(dict[str, Any], raw_images)
            if (
                doc["schema"] != "chat-archive.deployment-images.v1"
                or set(images) != {"runtime", "data-init", "caddy"}
                or not all(isinstance(ref, str) and IMAGE.fullmatch(ref) for ref in images.values())
            ):
                raise ValueError()
            return cast(dict[str, str], images)
        except (KeyError, ValueError, TypeError):
            raise InstallError("本地镜像清单无效，请取得同版本的完整部署包。") from None

    def material(self, existing: bool) -> dict[str, str]:
        manifest = self.root / "deployment-release.json"
        upgrade = bool(getattr(self.args, "upgrade", False))
        if (existing or (self.root / "compose.yaml").exists()) and not upgrade:
            if not (self.root / "compose.yaml").is_file():
                raise InstallError(
                    "已有 .env 但部署文件不完整，保留现状；请恢复同版本部署包，不自动换版本。"
                )
            if manifest.is_symlink():
                raise InstallError("部署清单不能是链接。")
            if not manifest.exists():
                images_file = self.root / "images.json"
                if not images_file.exists():
                    return {}
                return self._read_images_json(images_file)
            try:
                raw_doc = json.loads(manifest.read_text())
                if not isinstance(raw_doc, dict):
                    raise ValueError()
                doc = cast(dict[str, Any], raw_doc)
                bundle = cast(dict[str, Any], doc["bundle"])
                validated = validate_release(
                    doc,
                    str(doc.get("source_manifest_url", bundle["url"])),
                    require_signature=False,
                )
                return cast(dict[str, str], validated["images"])
            except (ValueError, KeyError, TypeError):
                raise InstallError("已保存的部署清单无效，保留配置并停止。") from None
        if upgrade and getattr(self.args, "from_bundle", False):
            bundle_images = Path(getattr(self.args, "bundle_dir", str(self.root))) / "images.json"
            images_file = bundle_images if bundle_images.exists() else self.root / "images.json"
            if not images_file.exists():
                raise InstallError("离线部署包缺少 images.json，无法升级。")
            return self._read_images_json(images_file)
        if manifest.is_symlink():
            raise InstallError("部署清单不能是链接。")
        previous_doc: dict[str, Any] | None = None
        if manifest.is_file():
            try:
                raw_prev: object = json.loads(manifest.read_text(encoding="utf-8"))
                if isinstance(raw_prev, dict):
                    previous_doc = cast(dict[str, Any], raw_prev)
            except (OSError, ValueError, json.JSONDecodeError):
                previous_doc = None
        print("正在取得经过 HTTPS、Ed25519 签名与摘要校验的部署材料……", flush=True)
        try:
            release = validate_release(
                json.loads(fetch(self.args.manifest_url, 131072)),
                self.args.manifest_url,
                require_signature=not bool(getattr(self.args, "allow_unsigned_legacy", False)),
                previous=previous_doc,
            )
        except json.JSONDecodeError:
            raise InstallError("部署清单不是有效 JSON，停止安装。") from None
        bundle_info = cast(dict[str, Any], release["bundle"])
        images_info = cast(dict[str, str], release["images"])
        package = fetch(str(bundle_info["url"]), MAX_BUNDLE)
        extract_bundle(package, self.root, bundle_info, images_info)
        release["source_manifest_url"] = self.args.manifest_url
        manifest.write_text(json.dumps(release, ensure_ascii=False, indent=2), encoding="utf-8")
        return images_info

    def settings(self, old: dict[str, str], images: dict[str, str]) -> dict[str, str]:
        supplied: dict[str, object] = {
            "site": self.args.site or ("archive." + self.args.domain if self.args.domain else None),
            "email": self.args.email,
            "server_image": self.args.server_image,
            "data_init_image": self.args.data_init_image,
            "https_port": self.args.https_port,
            "http_port": self.args.http_port,
            "api_port": self.args.api_port,
        }
        if supplied["site"] is not None:
            supplied["site"] = checked_site(str(supplied["site"]))
        if getattr(self.args, "upgrade", False):
            merge_config(
                old,
                {
                    key: value
                    for key, value in supplied.items()
                    if key not in {"server_image", "data_init_image"}
                },
            )
            values = old.copy()
            values["SERVER_IMAGE"] = str(
                supplied["server_image"] or images.get("runtime", "") or values.get("SERVER_IMAGE", "")
            )
            values["DATA_INIT_IMAGE"] = str(
                supplied["data_init_image"]
                or images.get("data-init", "")
                or values.get("DATA_INIT_IMAGE", "")
            )
            values["CADDY_IMAGE"] = str(
                images.get("caddy") or values.get("CADDY_IMAGE") or OFFICIAL_CADDY
            )
            if not all(
                IMAGE.fullmatch(values[k]) for k in ("SERVER_IMAGE", "DATA_INIT_IMAGE", "CADDY_IMAGE")
            ):
                raise InstallError(
                    "部署包没有提供经核验的镜像摘要，请维护者提供完整部署清单；不用自行填写镜像名。"
                )
            return values
        if old and not self.args.configure:
            return merge_config(old, supplied)
        values = old.copy() if old else load_env(self.root / ".env.example")
        site = supplied["site"] or tty_input(
            "网站完整域名（例如 liaoji.example.com）",
            configured_site(old) if old else "",
        )
        email = supplied["email"] or tty_input(
            "证书联系邮箱", old.get("CHAT_ARCHIVE_ACME_EMAIL", "")
        )
        checked_site(str(site))
        if not re.fullmatch(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", str(email)):
            raise InstallError("邮箱格式不正确，请重新填写。")
        values.update(
            CHAT_ARCHIVE_SITE=str(site),
            CHAT_ARCHIVE_DOMAIN=str(site).removeprefix("archive."),
            CHAT_ARCHIVE_ACME_EMAIL=str(email),
        )
        for flag, key, default in [
            ("https_port", "CHAT_ARCHIVE_HTTPS_PORT", "8443"),
            ("http_port", "CHAT_ARCHIVE_HTTP_PORT", "80"),
            ("api_port", "CHAT_ARCHIVE_API_PORT", "8080"),
        ]:
            raw_port = supplied[flag]
            port_value: str | int = (
                raw_port if isinstance(raw_port, (str, int)) else (values.get(key) or default)
            )
            values[key] = str(port(port_value))
        new_origin = site_origin(str(site), values["CHAT_ARCHIVE_HTTPS_PORT"])
        if not old:
            if not getattr(self.args, "no_webauthn", False):
                values["CHAT_ARCHIVE_WEBAUTHN_RP_ID"] = str(site)
                values["CHAT_ARCHIVE_WEBAUTHN_ORIGINS"] = new_origin
        else:
            old_site = configured_site(old)
            old_origin = site_origin(old_site, old.get("CHAT_ARCHIVE_HTTPS_PORT", "8443"))
            if str(site) != old_site and old.get("CHAT_ARCHIVE_WEBAUTHN_RP_ID"):
                if not getattr(self.args, "update_webauthn", False):
                    raise InstallError(
                        "已设置通行密钥身份，改域名需先按迁移手册处理；如确认同步迁移请加 --update-webauthn，原配置已保留。"
                    )
                values["CHAT_ARCHIVE_WEBAUTHN_RP_ID"] = str(site)
                values["CHAT_ARCHIVE_WEBAUTHN_ORIGINS"] = new_origin
            elif (
                old.get("CHAT_ARCHIVE_WEBAUTHN_RP_ID") == str(site)
                and old.get("CHAT_ARCHIVE_WEBAUTHN_ORIGINS") == old_origin
            ):
                values["CHAT_ARCHIVE_WEBAUTHN_ORIGINS"] = new_origin
        values["SERVER_IMAGE"] = str(
            supplied["server_image"] or values.get("SERVER_IMAGE") or images.get("runtime", "")
        )
        values["DATA_INIT_IMAGE"] = str(
            supplied["data_init_image"]
            or values.get("DATA_INIT_IMAGE")
            or images.get("data-init", "")
        )
        values["CADDY_IMAGE"] = images.get("caddy") or values.get("CADDY_IMAGE") or OFFICIAL_CADDY
        if not all(
            IMAGE.fullmatch(values[k]) for k in ("SERVER_IMAGE", "DATA_INIT_IMAGE", "CADDY_IMAGE")
        ):
            raise InstallError(
                "部署包没有提供经核验的镜像摘要，请维护者提供完整部署清单；不用自行填写镜像名。"
            )
        return values

    def preflight(self) -> None:
        site = configured_site(self.env)
        checked_site(site)
        try:
            socket.getaddrinfo(site, None, type=socket.SOCK_STREAM)
        except socket.gaierror:
            raise InstallError(
                "域名尚不能解析。请在 DNS 中给此完整域名添加记录，等待生效后重跑。"
            ) from None
        owned: set[int] = set()
        ids = self.run(
            [
                "docker",
                "ps",
                "-q",
                "--filter",
                "label=com.docker.compose.project=" + self.project,
            ],
            capture=True,
            optional=True,
        )
        if ids:
            try:
                format_arg = '{"directory":{{json (index .Config.Labels "com.docker.compose.project.working_dir")}},"ports":{{json .NetworkSettings.Ports}}}'
                details = self.run(
                    ["docker", "inspect", "--format", format_arg, *ids.split()],
                    capture=True,
                )
                for line in details.splitlines():
                    raw_container: object = json.loads(line)
                    if not isinstance(raw_container, dict):
                        raise ValueError()
                    container = cast(dict[str, Any], raw_container)
                    if (
                        container.get("directory")
                        and Path(str(container["directory"])).absolute() != self.root
                    ):
                        raise InstallError(
                            "相同项目名已由另一部署目录使用，未修改该服务；请为新实例使用独立目录/项目名。"
                        )
                    ports = cast(dict[str, Any], container.get("ports") or {})
                    for bindings in ports.values():
                        binding_list = cast(list[dict[str, Any]], bindings or [])
                        owned.update(int(b["HostPort"]) for b in binding_list)
            except (ValueError, KeyError, TypeError):
                raise InstallError("无法核对本实例的端口归属，停止避免影响其他服务。") from None
        numbers = [
            port(self.env.get(k, v))
            for k, v in [
                ("CHAT_ARCHIVE_HTTP_PORT", "80"),
                ("CHAT_ARCHIVE_HTTPS_PORT", "8443"),
                ("CHAT_ARCHIVE_API_PORT", "8080"),
            ]
        ]
        if len(set(numbers)) != 3:
            raise InstallError("HTTP、HTTPS、API 端口不能相同，请重新选择。")
        for index, number in enumerate(numbers):
            if number in owned:
                continue
            for attempt in range(4):
                with socket.socket() as probe:
                    try:
                        probe.bind(("127.0.0.1" if index == 2 else "0.0.0.0", number))
                        break
                    except OSError:
                        pass
                if not can_prompt() or attempt == 3:
                    raise InstallError(
                        f"端口 {number} 已被其他服务占用，未停止该服务。请用 --http-port/--https-port/--api-port 选择可用端口；已有配置可加 --configure。"
                    ) from None
                if (self.root / ".env").exists() and not self.args.configure:
                    if (
                        tty_input(
                            "端口被其他服务占用。是否修改本实例端口并备份旧配置？y/n",
                            "n",
                        )
                        != "y"
                    ):
                        raise InstallError("原配置已保留，未停止或修改其他服务。")
                    self.args.configure = True
                label = ("HTTP", "HTTPS", "API")[index]
                number = port(tty_input(f"{label} 端口已占用，请填写替代端口"))
                if number in numbers:
                    raise InstallError("不同服务不能使用相同端口，请重新运行选择。")
                numbers[index] = number
                self.env[
                    (
                        "CHAT_ARCHIVE_HTTP_PORT",
                        "CHAT_ARCHIVE_HTTPS_PORT",
                        "CHAT_ARCHIVE_API_PORT",
                    )[index]
                ] = str(number)
                old_origin = self.env.get("CHAT_ARCHIVE_PUBLIC_ORIGIN", "")
                new_origin = site_origin(site, numbers[1])
                self.env["CHAT_ARCHIVE_PUBLIC_ORIGIN"] = new_origin
                if old_origin and self.env.get("CHAT_ARCHIVE_WEBAUTHN_ORIGINS") == old_origin:
                    self.env["CHAT_ARCHIVE_WEBAUTHN_ORIGINS"] = new_origin
        print("[通过] 域名解析与本机端口；公网入站还会在 HTTPS 验证时检查", flush=True)

    def save(self, exists: bool) -> None:
        path = self.root / ".env"
        if path.is_symlink():
            raise InstallError("配置路径是链接，未修改任何文件。")
        if exists and not self.args.configure and not getattr(self.args, "upgrade", False):
            return
        text = "".join(key + "=" + value + "\n" for key, value in self.env.items())
        if exists:
            backup = self.root / ".env.previous"
            if backup.is_symlink():
                raise InstallError("配置备份路径是链接，停止并保留现状。")
            shutil.copyfile(path, backup)
            backup.chmod(0o600)
            with tempfile.NamedTemporaryFile(
                dir=self.root, prefix=".env.new-", delete=False
            ) as handle:
                handle.write(text.encode())
                temporary = Path(handle.name)
            os.replace(temporary, path)
        else:
            with path.open("x", encoding="utf-8") as handle:
                handle.write(text)
        path.chmod(0o600)

    def verify_https(self) -> None:
        origin = self.env["CHAT_ARCHIVE_PUBLIC_ORIGIN"]
        last = "网络或服务尚未就绪"
        for _ in range(self.args.wait_seconds // 2 + 1):
            try:
                raw_data: object = json.loads(fetch(origin + "/api/v1/health", 65536))
                html = fetch(origin + "/setup", 1024 * 1024)
                data = cast(dict[str, Any], raw_data) if isinstance(raw_data, dict) else None
                if (
                    data is not None
                    and data.get("status") == "ok"
                    and data.get("runtime_profile") == "self_hosted"
                    and b'id="app"' in html
                ):
                    print("[通过] HTTPS 证书、API 和配置页面", flush=True)
                    return
                last = "HTTPS 地址没有返回本应用的健康与配置页面"
            except (InstallError, ValueError):
                last = "HTTPS 验证失败：请检查 DNS 是否指向本机、公网 80/HTTPS 端口、安全组和证书；内部服务已保留"
            time.sleep(2)
        raise InstallError(last + "。排除问题后原样重跑，不需要删除数据。")

    def _require_systemd(self) -> None:
        if cast(Any, os).geteuid() != 0:
            raise InstallError("配置宿主机自动更新助手需要管理员权限，请使用 sudo 运行。")
        if not Path("/run/systemd/system").exists() or shutil.which("systemctl") is None:
            raise InstallError(
                "当前系统未检测到 systemd（如 NAS / 1Panel / 轻量容器环境），无法启用宿主机自动更新助手；"
                "日常小版本更新仍可在网页直接一键完成，大版本升级请使用 CLI 命令：cd /opt/liaoji-server && sudo sh ./install.sh --upgrade。"
            )

    def _write_host_capabilities(self, *, enabled: bool, timer_enabled: bool = False) -> None:
        ipc_dir = self.root / "updater-ipc"
        if ipc_dir.is_symlink():
            raise InstallError("updater-ipc 路径是链接，停止操作。")
        ipc_dir.mkdir(parents=True, exist_ok=True, mode=0o770)
        try:
            cast(Any, os).chown(ipc_dir, 10001, 10001)
            ipc_dir.chmod(0o770)
        except OSError:
            pass
        caps_path = ipc_dir / "host-capabilities.json"
        if caps_path.is_symlink():
            raise InstallError("host-capabilities.json 路径是链接，停止操作。")
        caps_doc = {
            "schema": "chat-archive.host-updater-capabilities.v1",
            "enabled": enabled,
            "timer_enabled": timer_enabled,
            "updated_at": int(time.time()),
        }
        payload = (json.dumps(caps_doc, ensure_ascii=True, indent=2, sort_keys=True) + "\n").encode("utf-8")
        # Atomic O_CREAT|O_EXCL|O_NOFOLLOW write + fchmod to eliminate root symlink TOCTOU
        # inside container-owned updater-ipc directory (PSU-2.331 R-03).
        tmp_path = ipc_dir / f".host-capabilities.{os.getpid()}.{time.time_ns()}.tmp"
        open_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        fd = os.open(str(tmp_path), open_flags, 0o644)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
                fchmod = getattr(os, "fchmod", None)
                if callable(fchmod):
                    try:
                        fchmod(handle.fileno(), 0o644)
                    except OSError:
                        pass
            os.replace(tmp_path, caps_path)
        except BaseException:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def _render_unit(self, filename: str) -> str:
        source = self.root / filename
        if not source.is_file() or source.is_symlink():
            raise InstallError(f"缺少宿主机更新助手模板文件 {filename}，请先通过官方部署包升级或安装。")
        return source.read_text(encoding="utf-8").replace("/opt/liaoji-server", str(self.root))

    def manage_host_updater(self) -> None:
        self._require_systemd()
        systemd_dir = Path("/etc/systemd/system")
        enable = bool(getattr(self.args, "enable_host_updater", False))
        disable = bool(getattr(self.args, "disable_host_updater", False))
        enable_timer = bool(getattr(self.args, "enable_auto_upgrade_timer", False))
        disable_timer = bool(getattr(self.args, "disable_auto_upgrade_timer", False))

        if enable:
            if not (self.root / "host_updater.py").is_file():
                raise InstallError("缺少 host_updater.py，请先拉取最新部署包后再启用宿主机更新助手。")
            (systemd_dir / "liaoji-updater.service").write_text(
                self._render_unit("liaoji-updater.service"), encoding="utf-8"
            )
            (systemd_dir / "liaoji-updater.path").write_text(
                self._render_unit("liaoji-updater.path"), encoding="utf-8"
            )
            self._write_host_capabilities(enabled=True, timer_enabled=False)
            self.run(["systemctl", "daemon-reload"])
            self.run(["systemctl", "enable", "--now", "liaoji-updater.path"])
            print("[完成] 已启用宿主机镜像自动更新助手（liaoji-updater.path），网页设置页现可一键触发完整镜像升级。", flush=True)
            return

        if disable:
            self.run(["systemctl", "disable", "--now", "liaoji-updater.path"], optional=True)
            self.run(["systemctl", "disable", "--now", "liaoji-updater.timer"], optional=True)
            for unit in (
                "liaoji-updater.path",
                "liaoji-updater.service",
                "liaoji-updater.timer",
                "liaoji-updater-timer.service",
            ):
                (systemd_dir / unit).unlink(missing_ok=True)
            self.run(["systemctl", "daemon-reload"], optional=True)
            self._write_host_capabilities(enabled=False, timer_enabled=False)
            print("[完成] 已停用并移除宿主机镜像自动更新助手。", flush=True)
            return

        if enable_timer:
            if not (self.root / "host_updater.py").is_file():
                raise InstallError("缺少 host_updater.py，无法启用定时自动升级。")
            timer_service = (
                "[Unit]\n"
                "Description=Liaoji scheduled nightly verified upgrade helper\n"
                "After=network-online.target docker.service\n"
                "Wants=network-online.target\n\n"
                "[Service]\n"
                "Type=oneshot\n"
                f"ExecStart=/usr/bin/python3 {self.root}/host_updater.py --install-dir {self.root} --timer-channel stable\n"
                "NoNewPrivileges=yes\n"
                "ProtectHome=yes\n"
                "PrivateTmp=yes\n"
                f"ReadWritePaths={self.root}\n"
                "TimeoutStartSec=660\n"
            )
            (systemd_dir / "liaoji-updater-timer.service").write_text(timer_service, encoding="utf-8")
            (systemd_dir / "liaoji-updater.timer").write_text(
                self._render_unit("liaoji-updater.timer"), encoding="utf-8"
            )
            self._write_host_capabilities(enabled=True, timer_enabled=True)
            self.run(["systemctl", "daemon-reload"])
            self.run(["systemctl", "enable", "--now", "liaoji-updater.timer"])
            print("[完成] 已启用每日 04:00 随机延迟无人值守定时升级（liaoji-updater.timer）。", flush=True)
            return

        if disable_timer:
            self.run(["systemctl", "disable", "--now", "liaoji-updater.timer"], optional=True)
            (systemd_dir / "liaoji-updater.timer").unlink(missing_ok=True)
            (systemd_dir / "liaoji-updater-timer.service").unlink(missing_ok=True)
            self.run(["systemctl", "daemon-reload"], optional=True)
            path_enabled = (systemd_dir / "liaoji-updater.path").is_file()
            self._write_host_capabilities(enabled=path_enabled, timer_enabled=False)
            print("[完成] 已停用无人值守定时升级（liaoji-updater.timer）。", flush=True)
            return

    def execute(self) -> None:
        if platform.system() != "Linux" or platform.machine() not in {
            "x86_64",
            "amd64",
        }:
            raise InstallError("此部署入口仅支持 Linux amd64；Windows 请使用桌面安装包。")
        if any(
            getattr(self.args, flag, False)
            for flag in (
                "enable_host_updater",
                "disable_host_updater",
                "enable_auto_upgrade_timer",
                "disable_auto_upgrade_timer",
            )
        ):
            self.manage_host_updater()
            return
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        for name in BUNDLE_FILES | {
            ".env",
            ".env.previous",
            "deployment-release.json",
            ".install.lock",
            "install.log",
        }:
            if (self.root / name).is_symlink():
                raise InstallError("部署目录含配置/日志链接，停止并保留所有现状。")
        import fcntl

        fcntl_mod: Any = fcntl
        lockpath = self.root / ".install.lock"
        if lockpath.is_symlink():
            raise InstallError("安装锁不能是链接。")
        self.lock = lockpath.open("a")
        try:
            fcntl_mod.flock(self.lock, fcntl_mod.LOCK_EX | fcntl_mod.LOCK_NB)
        except OSError:
            raise InstallError("另一个安装进程正在使用此目录，请等待它结束。") from None
        path = self.root / ".env"
        exists = path.exists()
        upgrade = bool(getattr(self.args, "upgrade", False))
        if upgrade and not exists:
            raise InstallError("此目录尚无配置，请先运行安装入口完成首次安装。")
        if (self.args.check or self.args.diagnose or self.args.print_setup_link) and not exists:
            raise InstallError("此目录尚无配置，请先运行安装入口，再检查或重新显示设置链接。")
        old = load_env(path) if exists else {}
        images = self.material(exists)
        self.env = self.settings(old, images)
        self.project = self.env.get("COMPOSE_PROJECT_NAME") or (
            self.root.name.lower().replace(".", "").replace(" ", "")
            if exists
            else "liaoji-" + hashlib.sha256(str(self.root).encode()).hexdigest()[:10]
        )
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", self.project):
            raise InstallError("项目名格式不正确，请选择新的独立部署目录。")
        self.env["COMPOSE_PROJECT_NAME"] = self.project
        self.env["CHAT_ARCHIVE_SITE"] = configured_site(self.env)
        self.env["CHAT_ARCHIVE_PUBLIC_ORIGIN"] = site_origin(
            self.env["CHAT_ARCHIVE_SITE"],
            self.env.get("CHAT_ARCHIVE_HTTPS_PORT", "8443"),
        )
        if not all(
            IMAGE.fullmatch(self.env.get(k, ""))
            for k in ("SERVER_IMAGE", "DATA_INIT_IMAGE", "CADDY_IMAGE")
        ):
            raise InstallError("已有镜像引用不是不可变摘要，保留配置并停止。")
        self.dependencies()
        if self.args.print_setup_link:
            self.verify_https()
        else:
            self.preflight()
            self.save(exists)
            self.compose("config", "--quiet")
            if self.args.check or self.args.diagnose:
                if self.args.diagnose:
                    self.verify_https()
                print("检查完成；未拉取镜像、未启动或重启服务。")
                return
            print("正在拉取已核验镜像并启动服务……", flush=True)
            self.compose("pull", "api", "data-init", "caddy")
            self.compose("up", "-d", "--wait", "api", "caddy")
            self.verify_https()
        token = self.compose(
            "exec",
            "-T",
            "api",
            "cat",
            "/var/lib/chat-archive/browser-bootstrap-token",
            capture=True,
            optional=True,
        )
        if not token:
            try:
                raw_state: object = json.loads(
                    fetch(
                        self.env["CHAT_ARCHIVE_PUBLIC_ORIGIN"] + "/api/v1/capabilities",
                        131072,
                    )
                )
            except ValueError:
                raw_state = None
            if not isinstance(raw_state, dict):
                raise InstallError(
                    "无法确认服务的首次设置状态；服务与数据已保留，请稍后用 --print-setup-link 重试。"
                )
            state = cast(dict[str, Any], raw_state)
            if state.get("auth_state") == "setup_required":
                raise InstallError(
                    "服务尚待首次设置，但未能读取引导令牌；请检查容器权限后用 --print-setup-link 重试。"
                )
        if token and not re.fullmatch(r"[A-Za-z0-9._-]+", token):
            raise InstallError("引导令牌格式异常，未打印任何凭据。")
        link = (
            self.env["CHAT_ARCHIVE_PUBLIC_ORIGIN"]
            + "/setup"
            + ("#setupToken=" + token if token else "")
        )
        print(
            "\n安装完成。请在浏览器打开下方"
            + ("私有一次性配置链接（不要转发）：" if token else "地址，使用原口令继续：")
        )
        print(link)
        print("接下来按网页完成：口令 → 两步验证 → 附件存储 → 定期备份 → 连接电脑。")
        caps_file = self.root / "updater-ipc" / "host-capabilities.json"
        del caps_file
        host_updater_enabled = self._read_host_capabilities_enabled()
        if not self.args.print_setup_link and not host_updater_enabled:
            quoted_root = shlex.quote(str(self.root))
            install_dir_arg = (
                f" --install-dir {quoted_root}"
                if self.root != Path("/opt/liaoji-server")
                else ""
            )
            print(
                f"可选：如需后续在网页直接升级基础镜像，可运行：cd {quoted_root} && sudo sh ./install.sh --enable-host-updater{install_dir_arg}"
            )

    def _read_host_capabilities_enabled(self) -> bool:
        ipc_dir = self.root / "updater-ipc"
        if ipc_dir.is_symlink():
            return False
        caps_file = ipc_dir / "host-capabilities.json"
        flags = (
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0)
            | getattr(os, "O_BINARY", 0)
        )
        try:
            fd = os.open(str(caps_file), flags)
        except OSError:
            return False
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_size > 4096:
                return False
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = os.read(fd, 4097 - total)
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
                if total > 4096:
                    return False
            caps_raw: object = json.loads(b"".join(chunks).decode("utf-8"))
            return isinstance(caps_raw, dict) and cast(dict[str, Any], caps_raw).get("enabled") is True
        except (OSError, UnicodeError, json.JSONDecodeError):
            return False
        finally:
            os.close(fd)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="聊记一键引导部署；现有配置、数据、证书始终保留")
    parser.add_argument("--bundle-dir", default=str(Path(__file__).parent))
    parser.add_argument("--from-bundle", action="store_true", help="使用已核验当前目录离线部署包")
    parser.add_argument("--install-dir")
    parser.add_argument("--manifest-url", default=CHANNEL)
    parser.add_argument("--site", help="完整站点域名，不含协议/端口")
    parser.add_argument("--domain", help="旧入口兼容：基础域名，自动加 archive 前缀")
    parser.add_argument("--email")
    parser.add_argument("--server-image")
    parser.add_argument("--data-init-image")
    for name in ("http-port", "https-port", "api-port"):
        parser.add_argument("--" + name, type=int)
    parser.add_argument(
        "--configure",
        action="store_true",
        help="显式修改站点/端口，保留旧 .env.previous",
    )
    parser.add_argument(
        "--upgrade",
        action="store_true",
        help="拉取最新已核验镜像摘要并升级服务，保留现有配置与数据",
    )
    parser.add_argument(
        "--allow-unsigned-legacy",
        action="store_true",
        help="兼容过渡：显式允许未带 Ed25519 签名的旧版部署清单（默认拒绝）",
    )
    parser.add_argument(
        "--enable-host-updater",
        action="store_true",
        help="启用可选 systemd 宿主机镜像更新助手（liaoji-updater.path，不挂载 docker.sock）",
    )
    parser.add_argument(
        "--disable-host-updater",
        action="store_true",
        help="停用并移除 systemd 宿主机镜像更新助手",
    )
    parser.add_argument(
        "--enable-auto-upgrade-timer",
        action="store_true",
        help="启用可选每日定时无人值守镜像升级（liaoji-updater.timer，默认关闭）",
    )
    parser.add_argument(
        "--disable-auto-upgrade-timer",
        action="store_true",
        help="停用每日定时无人值守镜像升级",
    )
    parser.add_argument(
        "--no-webauthn",
        action="store_true",
        help="首次安装时不自动写入本机快捷解锁（WebAuthn）环境变量",
    )
    parser.add_argument(
        "--update-webauthn",
        action="store_true",
        help="使用 --configure 修改域名时同步更新通行密钥（WebAuthn）域名配置",
    )
    parser.add_argument(
        "--install-dependencies",
        action="store_true",
        help="明确同意在支持系统上安装官方 Docker 依赖",
    )
    parser.add_argument(
        "--compose-override",
        help="高级：显式使用自有反代/证书叠加文件，不关闭 HTTPS 校验",
    )
    parser.add_argument("--wait-seconds", type=int, default=90)
    parser.add_argument("--check", action="store_true")
    parser.add_argument(
        "--diagnose",
        action="store_true",
        help="检查配置及实际 HTTPS 页面，不重启服务，不输出令牌",
    )
    parser.add_argument("--print-setup-link", action="store_true")
    parser.add_argument("--menu", action="store_true", help="显示中文安装与维护菜单")
    arguments = list(sys.argv[1:] if argv is None else argv)
    args = parser.parse_args(arguments)
    instance = None
    try:
        if sys.version_info < (3, 10):
            raise InstallError(
                "此入口需要 Python 3.10 或更新版本；请使用 Ubuntu 22.04+/Debian 12+。"
            )
        if args.site and args.domain:
            raise InstallError("--site 与旧 --domain 不能同时使用。")
        if not 0 <= args.wait_seconds <= 600:
            raise InstallError("等待时间须为 0–600 秒。")
        # Context arguments select a location, not an operation. Explicit CLI
        # operations/values keep their noninteractive behavior for automation.
        context = {"--bundle-dir", "--install-dir", "--from-bundle", "--menu"}
        options = {item.split("=", 1)[0] for item in arguments if item.startswith("--")}
        operations = (
            args.check,
            args.diagnose,
            args.configure,
            args.print_setup_link,
            args.upgrade,
            args.enable_host_updater,
            args.disable_host_updater,
            args.enable_auto_upgrade_timer,
            args.disable_auto_upgrade_timer,
        )
        if args.menu and any(operations):
            raise InstallError("菜单与直接操作参数不能同时使用；请选择一种操作方式。")
        if sum(bool(flag) for flag in operations) > 1:
            raise InstallError("一次只能执行一项维护操作参数。")
        if args.menu or options <= context:
            if not can_prompt():
                raise InstallError("没有交互终端；请在服务器终端运行菜单，或显式指定操作参数。")
            action = select_action()
            if action is None:
                return 0
            if action != "install":
                setattr(args, action, True)
        instance = Installer(args)
        instance.execute()
        return 0
    except (InstallError, OSError, UnicodeError) as error:
        print(
            "\n未完成："
            + (
                str(error)
                if isinstance(error, InstallError)
                else "文件、权限或系统环境异常；原有数据已保留。"
            ),
            file=sys.stderr,
        )
        print(
            "重试：使用刚才相同的下载入口和参数；无需删除 .env 或数据卷。",
            file=sys.stderr,
        )
        return 2
    finally:
        if instance is not None and instance.lock is not None:
            instance.lock.close()


if __name__ == "__main__":
    raise SystemExit(main())

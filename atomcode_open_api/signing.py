"""
signing - AtomCode 请求签名实现

两套签名头：

1. fake_sign_headers() - 假签名头
   仅用于 api-ai.gitcode.com（serverless 通道）。该网关当前不验证签名
   值，只检查头是否存在。

2. sign_request_v1() - 官方 atomcode-signing-v1 真实签名
   用于 llm-api.atomgit.com（CodingPlan 通道）。2026-08-01 逆向自官方
   客户端（atomcode 5.0.3 + atomgit-opencode-bridge 交叉验证）：

   - MASTER_KEY: 硬编码 32 字节常量 XOR "atomcode" 循环字节
   - 盐(salt):   userId || 0x01 || le64(time_bucket) || sha256(token)
                 || sha256(client_version)
     time_bucket = floor(timestamp / 3600)（小时桶）
   - 密钥派生:   HKDF-SHA256(ikm=MASTER_KEY, salt=salt, info="atomcode-signing-v1")
   - 消息格式:   "v1\n{METHOD}\n{path}\n{timestamp}\n{nonce_hex}\n{body_hash_hex}"
   - 签名:       HMAC-SHA256(signing_key, msg)
   - 请求头:     X-AtomCode-Sig: "v1:{sig}"
                 X-AtomCode-Ts: {timestamp}
                 X-AtomCode-Nonce: {nonce_hex}
                 X-AtomCode-Alg: "1"
                 X-AtomCode-Ver: {client_version}

   注意: X-AtomCode-Ver 的值同时参与 salt 派生，因此签名与头必须使用
   同一版本号。client_version 需与官方客户端版本一致（如 5.0.3）。
"""

import hashlib
import hmac
import os
import time
from typing import Dict

# ---------------------------------------------------------------------------
# 官方 v1 签名常量（逆向自官方客户端）
# ---------------------------------------------------------------------------

# 主密钥常量（官方二进制硬编码），XOR "atomcode" 后为真实主密钥
_MASTER_KEY_HEX = "88063f9d306c7249efb907abebdd91397cf58a65b12cbce107334112370c1546"
_MASTER_KEY_XOR = b"atomcode"

# HKDF 参数
HKDF_INFO = b"atomcode-signing-v1"
HKDF_LENGTH = 32  # SHA-256 输出长度

# 盐中的分隔字节
_SALT_SEP = b"\x01"

# 官方客户端版本（参与盐派生，需与 X-AtomCode-Ver 头一致）
DEFAULT_CLIENT_VERSION = "5.0.3"


def _master_key() -> bytes:
    """还原官方主密钥: 常量 XOR 'atomcode' 循环字节"""
    key = bytearray(bytes.fromhex(_MASTER_KEY_HEX))
    for i in range(len(key)):
        key[i] ^= _MASTER_KEY_XOR[i % len(_MASTER_KEY_XOR)]
    return bytes(key)


def _le64(n: int) -> bytes:
    """小端 64 位整数"""
    return int(n).to_bytes(8, "little")


def derive_signing_key_v1(oauth_token: str, user_id: str, timestamp: int,
                          client_version: str = DEFAULT_CLIENT_VERSION) -> bytes:
    """
    HKDF-SHA256 派生签名密钥

    Args:
        oauth_token: AtomCode 的 access_token
        user_id: AtomCode 用户 ID（auth.toml 中 user.id）
        timestamp: Unix 秒级时间戳
        client_version: 客户端版本（参与盐派生）

    Returns:
        32 字节签名密钥
    """
    time_bucket = timestamp // 3600
    salt = (
        user_id.encode("utf-8")
        + _SALT_SEP
        + _le64(time_bucket)
        + hashlib.sha256(oauth_token.encode("utf-8")).digest()
        + hashlib.sha256(client_version.encode("utf-8")).digest()
    )
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    from cryptography.hazmat.primitives import hashes

    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=HKDF_LENGTH,
        salt=salt,
        info=HKDF_INFO,
    )
    return hkdf.derive(_master_key())


def build_canonical_msg_v1(method: str, path: str, body_hash: bytes,
                           timestamp: int, nonce: bytes) -> bytes:
    """
    构造官方 v1 签名消息

    格式: v1\\n{METHOD}\\n{path}\\n{timestamp}\\n{nonce_hex}\\n{body_hash_hex}
    """
    msg = "\n".join([
        "v1",
        method.upper(),
        path,
        str(timestamp),
        nonce.hex(),
        body_hash.hex(),
    ])
    return msg.encode("utf-8")


def sign_request_v1(method: str, path: str, body: bytes, oauth_token: str,
                    user_id: str,
                    client_version: str = DEFAULT_CLIENT_VERSION) -> Dict[str, str]:
    """
    为请求生成官方 v1 签名头（llm-api CodingPlan 通道）

    Args:
        method: HTTP 方法（POST）
        path: 请求路径（/v1/chat/completions）
        body: 请求体字节（必须与实际发送的请求体一致）
        oauth_token: OAuth access_token
        user_id: AtomCode 用户 ID
        client_version: 客户端版本（与 X-AtomCode-Ver 头一致）

    Returns:
        包含 X-AtomCode-* 签名头的字典
    """
    timestamp = int(time.time())
    nonce = os.urandom(16)
    body_hash = hashlib.sha256(body or b"").digest()

    signing_key = derive_signing_key_v1(oauth_token, user_id, timestamp, client_version)
    msg = build_canonical_msg_v1(method, path, body_hash, timestamp, nonce)
    sig = hmac.new(signing_key, msg, hashlib.sha256).hexdigest()

    return {
        "X-AtomCode-Sig": f"v1:{sig}",
        "X-AtomCode-Ts": str(timestamp),
        "X-AtomCode-Nonce": nonce.hex(),
        "X-AtomCode-Alg": "1",
        "X-AtomCode-Ver": client_version,
    }


def fake_sign_headers() -> Dict[str, str]:
    """
    生成假签名头（仅用于 api-ai.gitcode.com，该网关不验证签名值）

    Returns:
        包含签名头的字典（值为占位符）
    """
    return {
        "X-AtomCode-Sig": "atomcode-open-api",
        "X-AtomCode-Ts": str(int(time.time())),
        "X-AtomCode-Nonce": os.urandom(16).hex(),
        "X-AtomCode-Alg": "atomcode-signing-v1",
        "X-AtomCode-Ver": "v1",
    }

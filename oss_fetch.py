#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import argparse
import logging
import base64
from datetime import datetime
from typing import List, Optional, Tuple, Any

import oss2
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from cryptography.hazmat.primitives import hashes
import gzip

# 统一日志
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler("db_backup.log"),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger("oss_fetch")


# 复用 main.py 的派生逻辑；若导入失败，则本地提供一个兼容实现
try:
    # 避免执行 main()，main.py 有 __main__ 保护
    import main as backup_main  # type: ignore
    string_to_fernet_key = backup_main.string_to_fernet_key  # type: ignore
except Exception:  # pragma: no cover - 兜底
    def string_to_fernet_key(input_string: str, salt: Optional[bytes] = None) -> bytes:
        if salt is None:
            salt = b'static_salt_for_key_derivation'
        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA256(),
            length=32,
            salt=salt,
            iterations=100000,
        )
        return base64.urlsafe_b64encode(kdf.derive(input_string.encode()))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description='列出/下载并解密 OSS 备份文件')
    parser.add_argument('--access-key-id', default=os.environ.get('ACCESS_KEY_ID'), required=True, help='阿里云AccessKeyId')
    parser.add_argument('--access-key-secret', default=os.environ.get('ACCESS_KEY_SECRET'), required=True, help='阿里云AccessKeySecret')
    parser.add_argument('--oss-bucket', default=os.environ.get('OSS_BUCKET', 'nearoute-backup'), help='OSS存储桶名称')
    parser.add_argument('--oss-endpoint', default=os.environ.get('OSS_ENDPOINT', 'oss-cn-hongkong.aliyuncs.com'), help='OSS地域节点')

    parser.add_argument('--prefix', default=os.environ.get('OSS_PREFIX', 'database_backups/'), help='对象前缀，默认 database_backups/')
    parser.add_argument('--date', help='按日期筛选 YYYYMMDD，例如 20250316')
    parser.add_argument('--limit', type=int, default=50, help='列出条目上限')
    parser.add_argument('--latest', type=int, help='下载最近N个对象')

    parser.add_argument('--key', dest='object_key', help='要下载的对象Key（精确）')
    parser.add_argument('--output-dir', default=os.environ.get('OUTPUT_DIR', './downloads'), help='下载输出目录')

    parser.add_argument('--encryption-key', default=os.environ.get('ENCRYPTION_KEY'), help='用于解密的密钥（Fernet格式或原始口令）')

    parser.add_argument('--list', action='store_true', help='仅列出，不下载')
    parser.add_argument('--download', action='store_true', help='执行下载（配合 --key / --latest / --date 使用）')

    args = parser.parse_args()

    # 简单校验
    if not args.list and not args.download:
        # 默认仅列出
        args.list = True

    if args.download:
        if not args.object_key and not args.latest and not args.date:
            parser.error('下载模式需要 --key 或 --latest 或 --date 任一参数')

    return args


def build_bucket(args: argparse.Namespace) -> oss2.Bucket:
    auth = oss2.Auth(args.access_key_id, args.access_key_secret)
    bucket = oss2.Bucket(auth, args.oss_endpoint, args.oss_bucket)
    return bucket


def list_objects(bucket: oss2.Bucket, prefix: str, limit: int) -> List[Any]:
    results: List[Any] = []
    for obj in oss2.ObjectIterator(bucket, prefix=prefix):
        results.append(obj)
        if len(results) >= limit:
            break
    return results


def format_size(size: int) -> str:
    units = ['B', 'KB', 'MB', 'GB', 'TB']
    n = float(size)
    for u in units:
        if n < 1024.0:
            return f"{n:.2f}{u}"
        n /= 1024.0
    return f"{n:.2f}PB"


def ensure_dir(path: str) -> str:
    if not os.path.exists(path):
        os.makedirs(path, exist_ok=True)
    return path


def derive_fernet_key(encryption_key: Optional[str]) -> Optional[bytes]:
    if not encryption_key:
        return None
    try:
        # 如果已经是Fernet格式则可直接使用
        candidate = encryption_key.encode() if isinstance(encryption_key, str) else encryption_key
        Fernet(candidate)  # 验证
        return candidate  # type: ignore
    except Exception:
        # 从口令派生
        return string_to_fernet_key(encryption_key)


def select_latest_keys(bucket: oss2.Bucket, prefix: str, n: int, date_filter: Optional[str]) -> List[str]:
    objs = [o for o in oss2.ObjectIterator(bucket, prefix=prefix)]
    # 过滤日期
    if date_filter:
        objs = [o for o in objs if o.key.startswith(f"{prefix}{date_filter}/")]
    # 按最后修改时间排序（新->旧）
    objs.sort(key=lambda o: o.last_modified, reverse=True)
    return [o.key for o in objs[:n]]


def download_object(bucket: oss2.Bucket, key: str, output_dir: str) -> str:
    ensure_dir(output_dir)
    local_path = os.path.join(output_dir, os.path.basename(key))
    logger.info(f"下载: oss://{bucket.bucket_name}/{key} -> {local_path}")
    result = bucket.get_object(key)
    with open(local_path, 'wb') as f:
        chunk = result.read(1024 * 1024)
        while chunk:
            f.write(chunk)
            chunk = result.read(1024 * 1024)
    return local_path


def gunzip_file(gz_path: str) -> str:
    if not gz_path.endswith('.gz'):
        return gz_path
    target_path = gz_path[:-3]  # 去掉 .gz -> .enc
    logger.info(f"解压缩: {gz_path} -> {target_path}")
    with gzip.open(gz_path, 'rb') as gzf, open(target_path, 'wb') as out:
        while True:
            block = gzf.read(1024 * 1024)
            if not block:
                break
            out.write(block)
    return target_path


def decrypt_file(enc_path: str, fernet_key: bytes, output_path: Optional[str] = None) -> str:
    if not output_path:
        # 去掉 .enc 后缀
        if enc_path.endswith('.enc'):
            output_path = enc_path[:-4]
        else:
            output_path = enc_path + '.decrypted'
    logger.info(f"解密: {enc_path} -> {output_path}")
    with open(enc_path, 'rb') as f:
        encrypted = f.read()
    fernet = Fernet(fernet_key)
    data = fernet.decrypt(encrypted)
    with open(output_path, 'wb') as f:
        f.write(data)
    return output_path


def main() -> int:
    args = parse_args()
    bucket = build_bucket(args)

    # 列出
    if args.list:
        prefix = args.prefix
        if args.date:
            prefix = f"{prefix}{args.date}/"
        objs = list_objects(bucket, prefix=prefix, limit=args.limit)
        if not objs:
            logger.info("未找到对象")
        else:
            for o in objs:
                logger.info(f"{o.key}  {format_size(o.size)}  last_modified={o.last_modified}")

    # 下载
    if args.download:
        keys: List[str] = []
        if args.object_key:
            keys = [args.object_key]
        elif args.latest:
            keys = select_latest_keys(bucket, prefix=args.prefix, n=args.latest, date_filter=args.date)
            if not keys:
                logger.info("没有可下载的对象")
                return 0
        elif args.date:
            # 下载该日期全部对象
            prefix = f"{args.prefix}{args.date}/"
            keys = [o.key for o in list_objects(bucket, prefix=prefix, limit=10**9)]
        else:
            logger.error('未指定要下载的对象范围')
            return 1

        fernet_key = derive_fernet_key(args.encryption_key)
        if fernet_key is None:
            logger.warning('未提供解密密钥，将仅下载不解密。')

        for key in keys:
            try:
                local_gz = download_object(bucket, key, args.output_dir)
                local_enc = gunzip_file(local_gz)
                if fernet_key:
                    final_path = decrypt_file(local_enc, fernet_key)
                    logger.info(f"完成: {final_path}")
                else:
                    logger.info(f"完成(未解密): {local_enc}")
            except Exception as e:
                logger.error(f"处理对象失败: {key}，错误: {e}")
                return 1

    return 0


if __name__ == '__main__':
    exit(main())

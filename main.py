#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import time
import subprocess
import hashlib
import gzip
from datetime import datetime, timedelta
from cryptography.fernet import Fernet
import oss2
import logging
import argparse
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
import base64
import socket

# 配置日志
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler("db_backup.log"),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger("db_backup")

def parse_args():
    """解析命令行参数"""
    # 预处理环境变量，移除可能包含的 ${} 语法
    def clean_env_var(var_name, default=''):
        value = os.environ.get(var_name, default)
        # 如果值看起来像 ${SOMETHING}，则尝试再次查找真实的环境变量
        if isinstance(value, str) and value.startswith('${') and value.endswith('}'):
            actual_var = value[2:-1]  # 提取 SOMETHING
            return os.environ.get(actual_var, default)
        return value
    
    parser = argparse.ArgumentParser(description='数据库备份加密上传至阿里云OSS')
    parser.add_argument('--db-type', default=clean_env_var('DB_TYPE', 'mysql'), help='数据库类型: mysql 或 postgresql')
    parser.add_argument('--db-host', default=clean_env_var('DB_HOST', 'mysql-master'), help='数据库主机地址')
    parser.add_argument('--db-port', default=clean_env_var('DB_PORT', '3306'), help='数据库端口')
    parser.add_argument('--db-user', default=clean_env_var('DB_USER', 'root'), help='数据库用户名')
    parser.add_argument('--db-password', default=clean_env_var('DB_PASSWORD', ''), help='数据库密码')
    parser.add_argument('--db-name', default=clean_env_var('DB_NAME'), help='数据库名称')
    parser.add_argument('--encryption-key', default=clean_env_var('ENCRYPTION_KEY'), help='加密密钥，如不提供则自动生成')
    parser.add_argument('--local-only', action='store_true', default=os.environ.get('LOCAL_ONLY') == 'true', help='仅保存在本地，不上传到OSS')
    parser.add_argument('--access-key-id', default=os.environ.get('ACCESS_KEY_ID'), help='阿里云AccessKeyId')
    parser.add_argument('--access-key-secret', default=os.environ.get('ACCESS_KEY_SECRET'), help='阿里云AccessKeySecret')
    parser.add_argument('--oss-bucket', default=os.environ.get('OSS_BUCKET', 'nearoute-backup'), help='OSS存储桶名称')
    parser.add_argument('--oss-endpoint', default=os.environ.get('OSS_ENDPOINT', 'oss-cn-hongkong.aliyuncs.com'), help='OSS地域节点')
    parser.add_argument('--backup-dir', default=os.environ.get('BACKUP_DIR', '/data/backup'), help='本地备份目录')
    parser.add_argument('--retention-days', type=int, default=int(os.environ.get('RETENTION_DAYS', '7')), help='OSS上保留备份的天数')
    parser.add_argument('--mysql-cluster', action='store_true', default=os.environ.get('MYSQL_CLUSTER') == 'true', help='是否为MySQL集群(如Group Replication)，将调整备份参数与文件命名')
    parser.add_argument('--keep-local', action='store_true', default=os.environ.get('KEEP_LOCAL') == 'true', help='上传后保留本地备份文件')
    # MySQL TLS 相关可选参数
    parser.add_argument('--mysql-ssl-mode', default=os.environ.get('MYSQL_SSL_MODE'), help='MySQL TLS模式: DISABLED, PREFERRED, REQUIRED, VERIFY_CA, VERIFY_IDENTITY')
    parser.add_argument('--mysql-ssl-ca', default=os.environ.get('MYSQL_SSL_CA'), help='MySQL CA 证书路径，用于 VERIFY_CA/VERIFY_IDENTITY')
    parser.add_argument('--mysql-ssl-cert', default=os.environ.get('MYSQL_SSL_CERT'), help='MySQL 客户端证书路径（可选）')
    parser.add_argument('--mysql-ssl-key', default=os.environ.get('MYSQL_SSL_KEY'), help='MySQL 客户端证书私钥路径（可选）')
    parser.add_argument('--dump-timeout', type=int, default=int(os.environ.get('DUMP_TIMEOUT', '600')), help='导出进程整体超时（秒）')
    
    args = parser.parse_args()
    
    # 验证参数
    if not args.local_only:
        if not args.access_key_id:
            parser.error("使用OSS上传时，需要提供--access-key-id参数或ACCESS_KEY_ID环境变量")
        if not args.access_key_secret:
            parser.error("使用OSS上传时，需要提供--access-key-secret参数或ACCESS_KEY_SECRET环境变量")
    
    # 限定仅支持 MySQL 或 PostgreSQL
    if args.db_type and str(args.db_type).lower() not in ['mysql', 'postgresql']:
        parser.error("当前仅支持 MySQL 或 PostgreSQL 备份。")

    # 验证必需的数据库参数
    if not args.db_user:
        parser.error("请提供--db-user参数或DB_USER环境变量")
    if not args.db_password:
        parser.error("请提供--db-password参数或DB_PASSWORD环境变量")
    if not args.db_name:
        parser.error("请提供--db-name参数或DB_NAME环境变量")
        
    return args

def create_backup_dir(backup_dir):
    """创建备份目录"""
    if not os.path.exists(backup_dir):
        os.makedirs(backup_dir)
        logger.info(f"创建备份目录: {backup_dir}")
    return backup_dir

def generate_encryption_key():
    """生成加密密钥"""
    return Fernet.generate_key()

def string_to_fernet_key(input_string, salt=None):
    """将任意字符串转换为有效的Fernet密钥"""
    if salt is None:
        salt = b'static_salt_for_key_derivation'
        
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,  # 32字节 = 256位
        salt=salt,
        iterations=100000,  # 迭代次数越高越安全，但处理越慢
    )
    
    # 派生密钥并进行base64编码
    key = base64.urlsafe_b64encode(kdf.derive(input_string.encode()))
    return key

def ensure_clean_all_env_vars():
    """确保所有环境变量中不包含未解析的${VAR}格式"""
    for var_name, var_value in os.environ.items():
        if isinstance(var_value, str) and '${' in var_value and '}' in var_value:
            # 提取变量名
            inner_var = var_value.replace('${', '').replace('}', '')
            if inner_var in os.environ:
                # 使用内部变量的值替换
                os.environ[var_name] = os.environ[inner_var]
                logger.info(f"已解析环境变量: {var_name} = {os.environ[var_name]}")

def _tcp_connect_precheck(host: str, port: int, timeout_seconds: int) -> None:
    """在运行外部dump工具前进行TCP连接预检，尽早失败。
    成功则返回，失败抛出异常。
    """
    if not host:
        host = 'localhost'
    if timeout_seconds is None or timeout_seconds <= 0:
        timeout_seconds = 5
    try:
        with socket.create_connection((host, port), timeout=timeout_seconds):
            return
    except Exception as e:
        raise RuntimeError(f"TCP连接失败 {host}:{port} - {e}")

def dump_database(args, backup_dir):
    """从数据库导出数据"""
    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    if getattr(args, 'mysql_cluster', False):
        dump_file = os.path.join(backup_dir, f"{args.db_name}_cluster_{timestamp}.sql")
    else:
        dump_file = os.path.join(backup_dir, f"{args.db_name}_{timestamp}.sql")
    
    # 确保参数不包含未解析的环境变量
    def ensure_clean(value):
        if isinstance(value, str) and value.startswith('${') and value.endswith('}'):
            var_name = value[2:-1]
            return os.environ.get(var_name, '')
        return value
    
    # 清理参数
    args.db_host = ensure_clean(args.db_host)
    args.db_user = ensure_clean(args.db_user)
    args.db_password = ensure_clean(args.db_password)
    args.db_name = ensure_clean(args.db_name)
    
    try:
        if args.db_type.lower() == 'mysql':
            port = args.db_port or '3306'
            logger.info(f"数据库连接参数: host={args.db_host}, user={args.db_user}, db={args.db_name}")
            # TCP 预检，避免长时间卡住
            try:
                _tcp_connect_precheck(args.db_host or 'localhost', int(port), int(getattr(args, 'connect_timeout', 5)))
            except Exception as pre_e:
                logger.error(f"无法连接到数据库 {args.db_host}:{port}，请检查网络与防火墙: {pre_e}")
                raise
            cmd = [
                'mysqldump',
                f'--host={args.db_host or "localhost"}',
                f'--port={port}',
                f'--user={args.db_user or "root"}',
                '--single-transaction',
                '--routines',
                '--triggers',
                '--events',
            ]
            # 连接超时参数：部分 MariaDB mysqldump 不支持，改由 TCP 预检 + 进程总超时保障
            # TLS 选项兼容 MySQL 与 MariaDB 客户端
            ssl_mode = getattr(args, 'mysql_ssl_mode', None)
            ssl_ca = getattr(args, 'mysql_ssl_ca', None)
            ssl_cert = getattr(args, 'mysql_ssl_cert', None)
            ssl_key = getattr(args, 'mysql_ssl_key', None)
            if ssl_mode:
                normalized = str(ssl_mode).strip().upper()
                if normalized == 'DISABLED':
                    cmd.append('--skip-ssl')
                elif normalized in ['PREFERRED', 'REQUIRED']:
                    cmd.append('--ssl')
                elif normalized in ['VERIFY_CA', 'VERIFY_IDENTITY']:
                    cmd.append('--ssl')
                    if ssl_ca:
                        cmd.append(f'--ssl-ca={ssl_ca}')
                else:
                    # 未知取值：忽略，避免 unknown variable
                    pass
            # 证书参数（两类客户端均可用）
            if ssl_cert:
                cmd.append(f'--ssl-cert={ssl_cert}')
            if ssl_key:
                cmd.append(f'--ssl-key={ssl_key}')
            # 集群模式下，避免导出时强制注入 GTID 设置
            if getattr(args, 'mysql_cluster', False):
                cmd.append('--set-gtid-purged=OFF')
            # 末尾追加库名
            cmd.append(args.db_name)
        elif args.db_type.lower() == 'postgresql':
            port = args.db_port or '5432'
            # 设置环境变量来传递密码，避免命令行显示
            env = os.environ.copy()
            env['PGPASSWORD'] = args.db_password
            # TCP 预检
            try:
                _tcp_connect_precheck(args.db_host or 'localhost', int(port), int(getattr(args, 'connect_timeout', 5)))
            except Exception as pre_e:
                logger.error(f"无法连接到数据库 {args.db_host}:{port}，请检查网络与防火墙: {pre_e}")
                raise
            cmd = [
                'pg_dump',
                f'--host={args.db_host}',
                f'--port={port}',
                f'--username={args.db_user}',
                '--format=plain',
                '--no-owner',
                args.db_name
            ]
        else:
            raise ValueError(f"不支持的数据库类型: {args.db_type}")
        
        # 执行dump命令并将输出写入文件
        with open(dump_file, 'wb') as f:
            run_timeout = int(getattr(args, 'dump_timeout', 600))
            if args.db_type.lower() == 'postgresql':
                subprocess.run(cmd, stdout=f, stderr=subprocess.PIPE, check=True, env=env, timeout=run_timeout)
            else:
                # 使用环境变量传递 MySQL 密码，避免出现在命令行中
                env_mysql = os.environ.copy()
                env_mysql['MYSQL_PWD'] = args.db_password or ''
                subprocess.run(cmd, stdout=f, stderr=subprocess.PIPE, check=True, env=env_mysql, timeout=run_timeout)
        
        logger.info(f"数据库 {args.db_name} 导出成功: {dump_file}")
        return dump_file
        
    except subprocess.CalledProcessError as e:
        # 避免在日志中输出包含明文密码的命令行
        stderr_text = ''
        try:
            stderr_text = e.stderr.decode(errors='ignore') if e.stderr else ''
        except Exception:
            pass
        if stderr_text:
            logger.error(f"数据库导出失败: 退出码 {e.returncode}, 错误: {stderr_text.strip()[:2000]}")
        else:
            logger.error(f"数据库导出失败: 进程退出码 {e.returncode}")
        raise
    except subprocess.TimeoutExpired as e:
        logger.error(f"数据库导出超时: 超过 {getattr(args, 'dump_timeout', 600)} 秒仍未完成")
        raise

def encrypt_and_compress(file_path, encryption_key):
    """使用系统 gzip 先压缩再加密，输出 .sql.gz.enc"""
    gz_file = file_path + '.gz'
    try:
        logger.info(f"开始压缩(系统gzip): {file_path} -> {gz_file}")
        subprocess.run(['gzip', '-9', '-f', file_path], check=True)
    except subprocess.CalledProcessError as e:
        logger.error(f"系统 gzip 压缩失败，退出码 {e.returncode}")
        raise

    encrypted_file = gz_file + '.enc'
    try:
        with open(gz_file, 'rb') as f:
            gz_data = f.read()
        fernet = Fernet(encryption_key)
        encrypted_data = fernet.encrypt(gz_data)
        with open(encrypted_file, 'wb') as f:
            f.write(encrypted_data)
    except Exception as e:
        logger.exception(f"加密阶段出错: {e}")
        raise

    # 删除中间 .gz
    try:
        os.remove(gz_file)
    except Exception:
        logger.warning(f"删除临时文件失败: {gz_file}")

    logger.info(f"文件已压缩并加密: {encrypted_file}")
    return encrypted_file

def upload_to_oss(file_path, args):
    """上传文件到阿里云OSS"""
    # 确保OSS参数没有${VAR}格式
    oss_endpoint = args.oss_endpoint
    oss_bucket = args.oss_bucket
    
    # 再次检查格式
    if isinstance(oss_endpoint, str) and oss_endpoint.startswith('${'):
        var_name = oss_endpoint.strip('${}')
        oss_endpoint = os.environ.get(var_name, 'oss-cn-hongkong.aliyuncs.com')
        logger.info(f"已解析OSS端点: {oss_endpoint}")
    
    if isinstance(oss_bucket, str) and oss_bucket.startswith('${'):
        var_name = oss_bucket.strip('${}')
        oss_bucket = os.environ.get(var_name, 'nearoute-backup')
        logger.info(f"已解析OSS存储桶: {oss_bucket}")
    
    # 初始化OSSClient
    auth = oss2.Auth(args.access_key_id, args.access_key_secret)
    bucket = oss2.Bucket(auth, oss_endpoint, oss_bucket)
    
    # 上传文件
    file_name = os.path.basename(file_path)
    current_date = datetime.now().strftime('%Y%m%d')
    oss_path = f"database_backups/{current_date}/{file_name}"
    
    # 计算文件MD5值
    md5 = hashlib.md5()
    with open(file_path, 'rb') as f:
        for chunk in iter(lambda: f.read(8192), b''):
            md5.update(chunk)
    file_md5 = md5.hexdigest()
    
    # 上传并验证
    with open(file_path, 'rb') as f:
        result = bucket.put_object(oss_path, f)
    
    if result.status == 200:
        logger.info(f"文件上传成功: {oss_path}")
        return oss_path
    else:
        logger.error(f"文件上传失败: {result.status}")
        raise Exception(f"文件上传失败，HTTP状态码: {result.status}")

def cleanup_old_backups(args):
    """清理OSS上过期的备份"""
    # 初始化OSSClient
    auth = oss2.Auth(args.access_key_id, args.access_key_secret)
    bucket = oss2.Bucket(auth, args.oss_endpoint, args.oss_bucket)
    
    # 计算保留日期
    retention_date = (datetime.now().date() - timedelta(days=args.retention_days)).strftime('%Y%m%d')
    
    # 列出所有备份文件
    for obj in oss2.ObjectIterator(bucket, prefix='database_backups/'):
        # 从路径中提取日期 (database_backups/YYYYMMDD/filename)
        parts = obj.key.split('/')
        if len(parts) >= 3:
            backup_date = parts[1]
            if backup_date < retention_date:
                bucket.delete_object(obj.key)
                logger.info(f"删除过期备份: {obj.key}")

def cleanup_local_files(backup_files):
    """清理本地临时文件"""
    for file_path in backup_files:
        if os.path.exists(file_path):
            os.remove(file_path)
            logger.info(f"删除本地临时文件: {file_path}")

def main():
    """主函数"""
    # 确保环境变量被正确解析
    ensure_clean_all_env_vars()
    
    args = parse_args()
    backup_dir = create_backup_dir(args.backup_dir)
    
    # 获取或生成加密密钥
    encryption_key = None
    if args.encryption_key:
        # 使用提供的加密密钥
        try:
            # 检查是否已经是有效的Fernet密钥
            try:
                if isinstance(args.encryption_key, str):
                    test_key = args.encryption_key.encode()
                else:
                    test_key = args.encryption_key
                Fernet(test_key)
                encryption_key = test_key
                logger.info("使用提供的加密密钥（已符合Fernet格式）")
            except Exception:
                # 不是有效的Fernet密钥，将字符串转换为密钥
                encryption_key = string_to_fernet_key(args.encryption_key)
                logger.info("已将提供的字符串转换为有效的加密密钥")
        except Exception as e:
            logger.error(f"无法使用提供的字符串作为加密密钥: {str(e)}")
            return 1
    else:
        # 生成新密钥
        encryption_key = generate_encryption_key()
        logger.warning(f"已生成新的加密密钥: {encryption_key.decode()}")
        logger.warning("请保存此密钥以便将来解密备份文件！密钥不会被保存在任何地方。")
    
    try:
        # 导出数据库
        dump_file = dump_database(args, backup_dir)
    
        # 加密并压缩
        compressed_file = encrypt_and_compress(dump_file, encryption_key)
        
        # 如果不是仅本地模式，则上传到OSS
        if not args.local_only:
            # 上传到OSS
            oss_path = upload_to_oss(compressed_file, args)
            
            # 清理过期备份
            cleanup_old_backups(args)
            
            # 清理本地文件（除非显式要求保留）
            if not getattr(args, 'keep_local', False):
                cleanup_local_files([dump_file, compressed_file])
            
            logger.info("备份流程完成! 文件已上传到OSS")
        else:
            logger.info(f"备份流程完成! 文件已保存在本地: {compressed_file}")
        
    except Exception as e:
        logger.exception(f"备份过程中发生错误: {str(e)}")
        return 1
    
    return 0

if __name__ == "__main__":
    exit(main())
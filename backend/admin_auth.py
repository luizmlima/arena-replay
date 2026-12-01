"""Local administrator credentials; no password is stored in plaintext."""
import argparse
import getpass
import hashlib
import hmac
import json
import os
import secrets
from pathlib import Path
from tempfile import NamedTemporaryFile


def password_hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=32768, r=8, p=1, maxmem=64*1024*1024).hex()


def credentials_path(storage):
    return storage / 'config' / 'admin-credentials.json'


def provision(storage, password, reset=False):
    if not 16 <= len(password) <= 128:
        raise ValueError('Use uma senha de 16 a 128 caracteres.')
    path = credentials_path(storage)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError('Invalid credentials path')
    if path.exists() and not reset:
        raise ValueError('Credenciais já existentes. Use --reset apenas para substituí-las.')
    salt = secrets.token_bytes(16)
    with NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            os.fchmod(f.fileno(), 0o600)
            json.dump({'salt':salt.hex(), 'hash':password_hash(password,salt), 'mode':'password'}, f)
            f.flush(); os.fsync(f.fileno()); os.replace(tmp,path)
        finally:
            tmp.unlink(missing_ok=True)


def load_credentials(storage):
    path = credentials_path(storage)
    if path.is_symlink():
        raise ValueError('Invalid credentials path')
    if not path.exists():
        return None
    if path.stat().st_mode & 0o077:
        raise ValueError('Admin credentials must have mode 0600')
    return json.loads(path.read_text())


def verify(credentials, password):
    if not credentials or not 16 <= len(password) <= 128:
        return False
    if credentials.get('mode') != 'password' or 'totp' in credentials:
        return False
    return hmac.compare_digest(password_hash(password, bytes.fromhex(credentials['salt'])), credentials['hash'])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--storage',type=Path,default=Path('storage'))
    parser.add_argument('--reset',action='store_true')
    args=parser.parse_args()
    password=getpass.getpass('Nova senha administrativa (16+ caracteres): ')
    if password != getpass.getpass('Confirme a senha: '):
        parser.exit(1,'Senhas diferentes. Nada foi alterado.\n')
    try:
        provision(args.storage,password,reset=args.reset)
    except (OSError,ValueError) as exc:
        parser.exit(1,f'{exc}\n')
    print('Senha administrativa configurada. Não compartilhe a senha nem o arquivo de credenciais.')

if __name__=='__main__':
    main()

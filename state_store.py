"""Local encrypted state. Never commit the state or its key; no pickle loading."""
import json
import os
import tempfile
from pathlib import Path
from cryptography.fernet import Fernet, InvalidToken


def atomic_write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent, suffix='.tmp')
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


class StateStore:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.path = self.directory / 'operator_state.enc'
        self.key_path = self.directory / 'operator_state.key'

    def cipher(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        if not self.key_path.exists():
            if self.path.exists():
                raise ValueError('Ключ состояния потерян. Восстановите его из резервной копии.')
            # Exclusive create prevents accidentally replacing another process's key.
            fd = os.open(self.key_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, 'wb') as stream:
                stream.write(Fernet.generate_key())
                stream.flush()
                os.fsync(stream.fileno())
        return Fernet(self.key_path.read_bytes())

    def load(self):
        if not self.path.exists():
            return {}, {}
        try:
            obj = json.loads(self.cipher().decrypt(self.path.read_bytes()))
            if obj.get('version') != 1 or not all(isinstance(obj.get(k), dict) for k in ('pending','answers')):
                raise ValueError('Некорректный формат состояния')
            for key, row in {**obj['pending'], **obj['answers']}.items():
                if not isinstance(row, dict) or not isinstance(row.get('chat'), int):
                    raise ValueError('Некорректная запись состояния')
            return obj['pending'], obj['answers']
        except (InvalidToken, json.JSONDecodeError) as exc:
            raise ValueError('Состояние повреждено или ключ не подходит; файл не перезаписан.') from exc

    def save(self, pending, answers):
        raw = json.dumps({'version':1, 'pending':pending, 'answers':answers}, ensure_ascii=False).encode()
        atomic_write(self.path, self.cipher().encrypt(raw))

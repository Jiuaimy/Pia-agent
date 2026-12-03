"""Compile a single-file manuscript in Tectonic's untrusted input mode."""
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore

from fastapi import HTTPException, Response

_slots = BoundedSemaphore(2)


def compile_preview(source, bibliography=""):
    compiler = shutil.which('tectonic')
    if not compiler:
        raise HTTPException(503, '预览需要 Tectonic。安装后请重启本地服务。')
    if not _slots.acquire(blocking=False):
        raise HTTPException(429, '已有两份稿件正在编译，请稍后重试。')
    try:
        with TemporaryDirectory(prefix='pia-latex-') as temp:
            root = Path(temp)
            (root / 'references.bib').write_text(bibliography, encoding='utf-8')
            (root / 'main.tex').write_text(source, encoding='utf-8')
            env = {k: v for k, v in os.environ.items() if k.upper() in {
                'PATH', 'SYSTEMROOT', 'WINDIR', 'HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA',
                'TMP', 'TEMP', 'TMPDIR', 'LANG', 'XDG_CACHE_HOME', 'HTTPS_PROXY', 'HTTP_PROXY', 'NO_PROXY'}}
            with (root / 'compiler.log').open('w+b') as log:
                try:
                    proc = subprocess.run([compiler, '--untrusted', '--color', 'never', 'main.tex'],
                                          cwd=root, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=100)
                except subprocess.TimeoutExpired:
                    raise HTTPException(504, '编译超时。首次运行需要下载 TeX 宏包，请检查网络后重试。')
                pdf = root / 'main.pdf'
                if proc.returncode or not pdf.is_file():
                    log.seek(max(0, log.tell() - 2400))
                    detail = log.read().decode('utf-8', errors='replace').replace(temp, '.')
                    raise HTTPException(422, '编译失败\n' + detail)
                if pdf.stat().st_size > 24 * 1024 * 1024:
                    raise HTTPException(413, '预览 PDF 超过 24 MiB。')
                return Response(pdf.read_bytes(), media_type='application/pdf', headers={'Cache-Control': 'no-store'})
    finally:
        _slots.release()

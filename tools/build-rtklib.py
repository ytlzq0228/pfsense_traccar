#!/usr/bin/env python3
"""Build pinned RTKLIB-EX 2.5.1 with its native -nc supervisor mode.

Run on FreeBSD (the target or a compatible builder); no changes to the kernel.
"""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request

from rtklib_provenance import COMMIT, URL, REPOSITORY, VERSION, PATCH


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--source', type=Path)
    parser.add_argument('--prepare-only', action='store_true', help='create patched source tarball without a compiler')
    parser.add_argument('--output', type=Path, default=Path('build/native/rtkrcv'))
    args = parser.parse_args()
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='pftracker-rtklib-') as td:
        work = Path(td)
        if args.source:
            source = args.source.resolve()
        else:
            archive = work/'source.tgz'
            urllib.request.urlretrieve(URL, archive)
            with tarfile.open(archive) as tf:
                # Fixed upstream archive; reject traversal and links before extraction.
                for m in tf.getmembers():
                    if m.name.startswith('/') or '..' in Path(m.name).parts or m.issym() or m.islnk():
                        raise ValueError('Unsafe source archive member')
                tf.extractall(work)
            source = work/f'RTKLIB-{COMMIT}'
        tree = work/'build'
        shutil.copytree(source/'src', tree/'src')
        shutil.copytree(source/'app/consapp/rtkrcv', tree/'app/consapp/rtkrcv')
        path = tree/'app/consapp/rtkrcv/rtkrcv.c'
        # EX provides -nc itself; do not apply the old upstream -n patch.
        header = (tree/'src/rtklib.h').read_text()
        if '#define PATCH_LEVEL "2.5.1"' not in header or '"-nc"' not in path.read_text():
            raise ValueError('Expected RTKLIB-EX 2.5.1 source with native -nc support')
        # Use FreeBSD's default declarations for gettimeofday and BSD baud rates.
        marker = '#define _POSIX_C_SOURCE 200112L'
        portable = '#ifndef __FreeBSD__\n'+marker+'\n#endif'
        for filename in ('rtkcmn.c', 'stream.c'):
            common = tree/'src'/filename
            code = common.read_text()
            if portable not in code:
                if marker not in code:
                    raise ValueError('Missing expected feature-test definition: '+filename)
                common.write_text(code.replace(marker, portable, 1))
        shutil.copy2(source/'license.txt', tree/'license.txt')
        shutil.copy2(source/'readme.txt', tree/'readme.txt')
        makefile = path.parent/'gcc/makefile'
        recipe = '\nrtkrcv:\n\t$(CC) -o rtkrcv *.o $(LDLIBS)\n'
        if recipe not in makefile.read_text():
            makefile.write_text(makefile.read_text()+recipe)
        if args.prepare_only:
            with tarfile.open(output, 'w:gz') as tf:
                tf.add(tree, arcname='RTKLIB')
            return
        flags = '-O2 -std=gnu99 -I../../../../src -I.. -DTRACE -DENAGLO -DENAGAL -DENACMP -DENAQZS -DENAIRN -DNFREQ=4 -DNEXOBS=3 -DSVR_REUSEADDR'
        subprocess.run(['make', '-j4', 'CC=cc', f'CFLAGS={flags}', 'LDLIBS=-lm -lpthread'],
                       cwd=path.parent/'gcc', check=True)
        shutil.copy2(path.parent/'gcc/rtkrcv', output)
        subprocess.run(['strip', str(output)], check=True)
        output.chmod(0o755)
        license_file = source/'readme.txt'
        shutil.copy2(license_file, output.parent/'RTKLIB-readme.txt')
        shutil.copy2(source/'license.txt', output.parent/'RTKLIB-LICENSE.txt')
        info = {'upstream': URL, 'repository': REPOSITORY, 'version': VERSION,
                'commit': COMMIT, 'patch': PATCH, 'cflags': flags,
                'sha256': hashlib.sha256(output.read_bytes()).hexdigest(),
                'platform': subprocess.check_output(['uname','-sm'], text=True).strip()}
        output.with_suffix('.json').write_text(json.dumps(info, indent=2)+'\n')
        print(json.dumps(info))


if __name__ == '__main__':
    main()

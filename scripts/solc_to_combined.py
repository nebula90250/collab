#!/usr/bin/env python
"""Convert a solc standard-json output file into the JSON artifact format the
backend/tests expect: {"contracts": {"<file>:<Name>": {"abi": [...], "bin": "..."}}}.
"""

import json
import sys


def convert(src: str, dst: str) -> None:
    with open(src, encoding='utf-8-sig') as fh:
        data = json.load(fh)
    out: dict[str, dict] = {}
    for path, names in (data.get('contracts') or {}).items():
        for name, value in names.items():
            bytecode = (value.get('evm') or {}).get('bytecode', {}).get('object') or value.get('bin', '')
            out[f'{path}:{name}'] = {'abi': value['abi'], 'bin': bytecode}
    with open(dst, 'w', encoding='utf-8') as fh:
        json.dump({'contracts': out}, fh)
    print(f'wrote {dst}: {", ".join(sorted(out))}')


if __name__ == '__main__':
    convert(sys.argv[1], sys.argv[2])

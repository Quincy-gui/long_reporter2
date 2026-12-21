"""Match only within a named project source role. No filesystem lookups."""
from pathlib import PurePosixPath
import re
import unicodedata


def matches(path, spec):
    file = PurePosixPath(unicodedata.normalize('NFKC', path))
    return bool(re.search(spec.get('folder', ''), str(file.parent), re.I)
                and re.search(spec['file'], str(file) if spec.get('path') else file.name, re.I)
                and not (spec.get('exclude') and re.search(spec['exclude'], str(file), re.I)))

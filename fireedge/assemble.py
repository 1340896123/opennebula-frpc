"""Ship the remote entry, referenced chunks and notices, without source maps."""

import json
import re
import shutil
import sys
from pathlib import Path

tree, dest = map(Path, sys.argv[1:])
base = tree / "src/fireedge"
dist = base / "dist/modules/ResourcesModule"
dest.mkdir(parents=True, exist_ok=False)
names = set()
for js in dist.glob("*.js"):
    if js.name == "main.bundle.js":
        continue
    (dest / js.name).write_text(
        re.sub(r"\n//# sourceMappingURL=.*", "", js.read_text())
    )
    for src in json.loads(js.with_suffix(".js.map").read_text())["sources"]:
        m = re.search(r"\./node_modules/((?:@[^/]+/)?[^/]+)/", src)
        if m:
            names.add(m[1])
assert (dest / "remoteEntry.js").exists()
assert any("/one-tunnel/" in js.read_text() for js in dest.glob("*.js"))
shutil.copyfile(tree / "LICENSE", dest / "LICENSE")
notice = (tree / "NOTICE").read_text() + "\n" + (base / "LICENSE").read_text()
notice += "\nModified for the One Tunnel tab in VirtualRouter/Tabs and admin view.\n"
for name in sorted(names):
    d = base / "node_modules" / name
    if not (d / "package.json").exists():
        print("Missing manifest", name)
        continue
    meta = json.loads((d / "package.json").read_text())
    notice += f"\n\n--- {name} {meta['version']} {meta.get('license', '')} ---\n"
    files = [
        f
        for f in d.iterdir()
        if f.is_file()
        and f.name.lower().startswith(
            ("licence", "license", "notice", "copyright", "copying")
        )
    ]
    if not files:
        print("Missing notice", name, meta.get("license"), meta.get("author"))
    for f in files:
        notice += f.read_text(errors="replace") + "\n"
(dest / "NOTICE").write_text(notice)
print("ResourcesModule packaged", len(names), "dependency notices checked")

with (dest / "NOTICE").open("a") as f:
    f.write(
        "\nThe MIT license below applies to both react-router 5.2.1 and react-router-dom 5.3.0\n"
    )
    f.write(Path(__file__).with_name("REACT-ROUTER-LICENSE").read_text())

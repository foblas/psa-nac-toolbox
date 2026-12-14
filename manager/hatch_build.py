"""Ship the same NAC files in wheels and source distributions as in a checkout."""
import json
import sys
from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class PayloadHook(BuildHookInterface):
    def initialize(self, version, build_data):
        root = Path(self.root)
        if version == "editable" or (root / "src/nac_manager/apps.json").is_file():
            return  # Editable installs use the checkout. An sdist already contains the bundle.

        sys.path.insert(0, str(root.parent / "nac"))
        import nac_payload

        bundle = nac_payload.assemble()
        catalog = root / "build/apps.json"
        catalog.parent.mkdir(exist_ok=True)
        catalog.write_text(json.dumps(nac_payload.CATALOG, indent=2), encoding="utf-8")
        package = "src/nac_manager" if self.target_name == "sdist" else "nac_manager"
        include = build_data["force_include"]
        include[str(catalog)] = f"{package}/apps.json"
        for rel in nac_payload.sources():
            include[str(bundle / rel)] = f"{package}/payload/{rel}"

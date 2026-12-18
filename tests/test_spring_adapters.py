from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from rdplatform import spring_service as boot
from rdplatform.domain import PlatformError


class ExistingService(TestCase):
    def test_reviewed_existing_module_matches_only_its_workspace_project_and_whole_tree(self):
        with TemporaryDirectory() as directory:
            root=Path(directory)
            files=boot.starter_files()
            files[boot.PATH]=boot.healthy().replace("@Service", '@Service("partnerLedger")')
            for name,text in files.items():
                path=root/name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
            with self.assertRaises(PlatformError):
                boot.checked_sources(root)
            pins={p:sha256(text.encode()).hexdigest() for p,text in files.items()}
            registered = json.dumps({"lab/P-1/store":[pins]})
            with patch.dict(os.environ,AI_RD_SPRING_TRUST_JSON=registered):
                allowed=boot.trusted_versions("lab","P-1","store")
                self.assertEqual(boot.checked_sources(root,allowed),files)
                for key in [("another","P-1","store"),("lab","P-2","store"),("lab","P-1","coupon")]:
                    with self.assertRaises(PlatformError):
                        boot.checked_sources(root,boot.trusted_versions(*key))
                (root/"pom.xml").write_text(files["pom.xml"]+"\n")
                with self.assertRaises(PlatformError):
                    boot.checked_sources(root,allowed)
            with patch.dict(os.environ,AI_RD_SPRING_TRUST_JSON='{"lab/P-1/store":[{}]}'):
                with self.assertRaises(PlatformError):
                    boot.trusted_versions("lab","P-1","store")

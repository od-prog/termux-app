import sys
import json
import hashlib
from pathlib import Path
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from build_custom_prefix_package_support_catalogue import build_catalogue, REQUIRED_CHECKS, PREFIX, APP_PACKAGE

INDEX=b"""Package: alpha
Version: 1.0
Architecture: aarch64
Filename: pool/main/a/alpha.deb

Package: common
Version: 2.0
Architecture: all
Filename: pool/main/c/common.deb

Package: x86-only
Version: 1.0
Architecture: amd64
Filename: pool/main/x/x86-only.deb
"""

def evidence():
    commit="a"*40
    report={
        "result":"PASS","app_package":APP_PACKAGE,"prefix":PREFIX,"commit":commit,
        "device":{"ro.product.cpu.abilist":"arm64-v8a,armeabi-v7a"},
        "checks":{"apt_update":True,"apt_check":True,"installed_packages":True,
            "binaries_executed":True,"upgrade_attempted":True,"paths_in_custom_prefix":True,
            "no_official_repository":True,"device_test_pass":True}
    }
    report_hash=hashlib.sha256(json.dumps(report,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    return {
        "target":{"app_package":APP_PACKAGE,"prefix":PREFIX,"architecture":"aarch64","abi":"arm64-v8a"},
        "repository":{"signature_verified":True,"source_commit":commit},
        "packages":{"alpha":{"result":"PASS","checks":{name:True for name in REQUIRED_CHECKS},
            "device_report":report,"device_report_sha256":report_hash,
            "test_run":"https://github.com/od-prog/termux-app/actions/runs/123"}}
    }

class CatalogueTests(unittest.TestCase):
    def test_missing_evidence_never_marks_package_supported(self):
        result=build_catalogue(INDEX,None,target_arch="aarch64")
        self.assertEqual(result["counts"]["supported"],0)
        self.assertEqual(result["counts"]["experimental"],2)
        self.assertEqual(result["counts"]["unavailable"],1)

    def test_complete_target_package_evidence_is_supported(self):
        result=build_catalogue(INDEX,evidence(),target_arch="aarch64")
        alpha=next(x for x in result["packages"] if x["package"]=="alpha")
        self.assertEqual(alpha["status"],"supported")
        self.assertEqual(alpha["device_report_sha256"],evidence()["packages"]["alpha"]["device_report_sha256"])

    def test_incomplete_lifecycle_evidence_is_unverified(self):
        data=evidence()
        data["packages"]["alpha"]["checks"]["rollback"]=False
        result=build_catalogue(INDEX,data,target_arch="aarch64")
        alpha=next(x for x in result["packages"] if x["package"]=="alpha")
        self.assertEqual(alpha["status"],"unverified")
        self.assertEqual(result["counts"]["supported"],0)

    def test_wrong_prefix_or_unsigned_repository_never_supports(self):
        data=evidence()
        data["target"]["prefix"]="/data/data/com.termux/files/usr"
        result=build_catalogue(INDEX,data,target_arch="aarch64")
        self.assertEqual(result["counts"]["supported"],0)
        self.assertEqual(next(x for x in result["packages"] if x["package"]=="alpha")["status"],"unverified")

    def test_unknown_evidence_package_rejected(self):
        data=evidence()
        data["packages"]["not-in-index"]={"result":"PASS"}
        with self.assertRaisesRegex(ValueError,"absent from signed index"):
            build_catalogue(INDEX,data,target_arch="aarch64")

if __name__=="__main__":
    unittest.main()

#!/usr/bin/env python3
"""Disposable APT lifecycle/security integration test; never targets a phone."""
from __future__ import annotations
import argparse, gzip, hashlib, json, os, shutil, subprocess, tempfile
from datetime import datetime, timezone
from pathlib import Path

TOOLS = ("apt-get", "dpkg", "dpkg-deb", "dpkg-scanpackages", "gpg")

class Failure(RuntimeError): pass

class TestRoot:
    def __init__(self, base: Path, report: Path):
        self.base, self.report = base, report
        self.root, self.repo = base / "root", base / "repo"
        self.good, self.bad, self.key = base / "good-key", base / "bad-key", base / "trusted.gpg"
        self.logs, self.results = base / "logs", []
        for p in (self.root/"var/lib/dpkg", self.root/"var/lib/apt/lists/partial",
                  self.root/"var/cache/apt/archives/partial", self.root/"var/log/apt",
                  self.root/"etc/apt", self.repo/"pool/main", self.logs, self.good, self.bad):
            p.mkdir(parents=True, exist_ok=True)
        (self.root/"var/lib/dpkg/status").write_text("")
        (self.root/"etc/apt/sources.list").write_text(
            f"deb [signed-by={self.key}] file:{self.repo} stable main\n")
        self.keygen(self.good, "CZ G2 valid test key")
        self.keygen(self.bad, "CZ G2 wrong test key")
        self.cmd(["gpg","--batch","--homedir",str(self.good),"--export","--output",str(self.key)])
        self.package("libfixture","1.0",files={"usr/share/g2/libfixture":"dependency\n"})
        self.package("demo-fixture","1.0",depends="libfixture (>= 1.0)",
                     files={"usr/bin/demo-fixture":"#!/bin/sh\necho 1.0\n"}, executable=True)
        self.package("interrupted-fixture","1.0",postinst="#!/bin/sh\nexit 42\n")

    def cmd(self, args, *, check=True, log=None, input_text=None, cwd=None):
        env=os.environ.copy(); env["DEBIAN_FRONTEND"]="noninteractive"
        p=subprocess.run(args,input=input_text,text=True,stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE,env=env,cwd=cwd)
        combined=(p.stdout or "") + (p.stderr or "")
        if log: (self.logs/(log+".log")).write_text(combined)
        if check and p.returncode: raise Failure(f"{args}: exit {p.returncode}\n{combined}")
        return p

    def keygen(self, home, name):
        params=f"Key-Type: RSA\nKey-Length: 2048\nName-Real: {name}\nExpire-Date: 0\n%no-protection\n%commit\n"
        self.cmd(["gpg","--batch","--homedir",str(home),"--generate-key"],input_text=params)

    def package(self,name,version,depends="",files=None,executable=False,postinst=None,preinst=None):
        build=self.base/f"build-{name}-{version}"; shutil.rmtree(build,ignore_errors=True)
        (build/"DEBIAN").mkdir(parents=True)
        control=f"Package: {name}\nVersion: {version}\nArchitecture: all\nMaintainer: CZ G2 <test@example.invalid>\n"
        if depends: control+=f"Depends: {depends}\n"
        control+="Description: Disposable G2 test fixture\n"
        (build/"DEBIAN/control").write_text(control)
        if preinst:
            (build/"DEBIAN/preinst").write_text(preinst); (build/"DEBIAN/preinst").chmod(0o755)
        if postinst:
            (build/"DEBIAN/postinst").write_text(postinst); (build/"DEBIAN/postinst").chmod(0o755)
        for name_,content in (files or {}).items():
            target=build/name_; target.parent.mkdir(parents=True,exist_ok=True); target.write_text(content)
            if executable: target.chmod(0o755)
        deb=self.base/f"{name}_{version}_all.deb"
        self.cmd(["dpkg-deb","--build",str(build),str(deb)])
        shutil.copy2(deb,self.repo/"pool/main"/deb.name)

    def sign_repo(self, wrong=False):
        dist=self.repo/"dists/stable"; idx=dist/"main/binary-amd64"; idx.mkdir(parents=True,exist_ok=True)
        packages=self.cmd(["dpkg-scanpackages","--multiversion","pool","/dev/null"],cwd=self.repo).stdout.encode()
        (idx/"Packages").write_bytes(packages); (idx/"Packages.gz").write_bytes(gzip.compress(packages,mtime=0))
        date=datetime.now(timezone.utc).strftime("%a, %d %b %Y %H:%M:%S UTC")
        lines=["Origin: CZ G2 test","Label: CZ G2 test","Suite: stable","Codename: stable",
               "Architectures: amd64 all","Components: main",f"Date: {date}","Acquire-By-Hash: yes","SHA256:"]
        for rel in ("main/binary-amd64/Packages","main/binary-amd64/Packages.gz"):
            data=(dist/rel).read_bytes(); lines.append(f" {hashlib.sha256(data).hexdigest()} {len(data)} {rel}")
        (dist/"Release").write_text("\n".join(lines)+"\n")
        home=self.bad if wrong else self.good
        self.cmd(["gpg","--batch","--yes","--homedir",str(home),"--clearsign",
                  "--output",str(dist/"InRelease"),str(dist/"Release")])
        return dist

    def clear_apt_lists(self):
        lists=self.root/"var/lib/apt/lists"
        for entry in lists.iterdir():
            if entry.name in ("partial","lock"):
                continue
            if entry.is_dir(): shutil.rmtree(entry)
            else: entry.unlink()

    def apt(self,*args,check=True,log=None):
        opts=["-o",f"Dir::State::status={self.root}/var/lib/dpkg/status",
              "-o",f"Dir::State::lists={self.root}/var/lib/apt/lists",
              "-o",f"Dir::Cache::archives={self.root}/var/cache/apt/archives",
              "-o",f"Dir::Cache::pkgcache={self.root}/var/cache/apt/pkgcache.bin",
              "-o",f"Dir::Cache::srcpkgcache={self.root}/var/cache/apt/srcpkgcache.bin",
              "-o",f"Dir::State::extended_states={self.root}/var/lib/apt/extended_states",
              "-o",f"Dir::Log={self.root}/var/log/apt",
              "-o",f"Dir::Etc::sourcelist={self.root}/etc/apt/sources.list",
              "-o","Dir::Etc::sourceparts=-","-o","Dir::Etc::main=/dev/null",
              "-o","Dir::Etc::parts=-","-o","Dir::Etc::preferences=/dev/null",
              "-o","Dir::Etc::preferencesparts=-","-o","Dir::Etc::trusted=/dev/null",
              "-o","Dir::Etc::trustedparts=-","-o","Acquire::Languages=none",
              "-o",f"DPkg::Options::=--root={self.root}","-o",f"DPkg::Options::=--log={self.root}/var/log/dpkg.log",
              "-o","DPkg::Options::=--force-script-chrootless"]
        if args and args[0] == "update":
            opts += ["--error-on=any"]
        return self.cmd(["apt-get",*opts,*args],check=check,log=log)

    def version(self,pkg):
        return self.cmd(["dpkg-query","--admindir",str(self.root/"var/lib/dpkg"),
                         "-W","-f=$"+"{Version}",pkg],check=False).stdout.strip()

    def result(self,name,ok,detail=""):
        self.results.append({"test":name,"result":"PASS" if ok else "FAIL","detail":detail})

    def run(self):
        self.sign_repo()
        self.apt("update",log="update-initial")
        self.apt("install","-y","demo-fixture=1.0",log="install-v1")
        ok=self.version("demo-fixture")=="1.0" and self.version("libfixture")=="1.0"
        self.result("install_and_dependency_resolution",ok,
                    f"demo={self.version('demo-fixture')}; dependency={self.version('libfixture')}")
        self.apt("remove","-y","demo-fixture",log="remove-demo")
        removed=self.version("demo-fixture")==""
        retained=self.version("libfixture")=="1.0"
        self.apt("autoremove","-y",log="autoremove")
        autoremove=self.version("libfixture")==""
        self.result("removal_and_autoremove",removed and retained and autoremove,
                    f"removed={removed}; dependency_retained_before_autoremove={retained}; autoremove={autoremove}")
        self.apt("install","-y","demo-fixture=1.0",log="reinstall-v1")
        self.package("demo-fixture","2.0",depends="libfixture (>= 1.0)",
                     files={"usr/bin/demo-fixture":"#!/bin/sh\necho 2.0\n"},executable=True)
        self.sign_repo(); self.apt("update",log="update-v2")
        self.apt("install","-y","demo-fixture=2.0",log="upgrade-v2")
        up=self.version("demo-fixture")=="2.0"
        self.apt("install","-y","--allow-downgrades","demo-fixture=1.0",log="signed-downgrade")
        down=self.version("demo-fixture")=="1.0"
        self.result("signed_upgrade_and_downgrade",up and down,f"upgrade={up}; downgrade={down}")
        broken=self.apt("install","-y","interrupted-fixture=1.0",check=False,log="failed-configure")
        unpacked=self.version("interrupted-fixture")=="1.0"
        postinst=self.root/"var/lib/dpkg/info/interrupted-fixture.postinst"
        if postinst.exists(): postinst.write_text("#!/bin/sh\nexit 0\n"); postinst.chmod(0o755)
        repair=self.cmd(["dpkg","--root",str(self.root),"--admindir",str(self.root/"var/lib/dpkg"),"--log",str(self.root/"var/log/dpkg.log"),"--force-script-chrootless","--configure","-a"],check=False,log="dpkg-repair")
        state=self.cmd(["dpkg-query","--admindir",str(self.root/"var/lib/dpkg"),
                        "-W","-f=$"+"{Status}","interrupted-fixture"],check=False).stdout.strip()
        configured=state=="install ok installed"
        self.result("interrupted_configuration_repair",
                    broken.returncode!=0 and unpacked and repair.returncode==0 and configured,
                    f"initial_exit={broken.returncode}; unpacked={unpacked}; repair_exit={repair.returncode}; configured={configured}")
        dist=self.sign_repo(); packages=dist/"main/binary-amd64/Packages"
        compressed=packages.with_name("Packages.gz")
        original=packages.read_bytes(); original_gz=compressed.read_bytes()
        packages.write_bytes(original+b"\n# tampered\n")
        compressed.write_bytes(gzip.compress(packages.read_bytes(),mtime=0))
        self.clear_apt_lists()
        bad_index=self.apt("update",check=False,log="reject-tampered-packages")
        self.result("reject_tampered_packages_metadata",bad_index.returncode!=0,f"apt_exit={bad_index.returncode}")
        packages.write_bytes(original); compressed.write_bytes(original_gz)
        (dist/"InRelease").unlink(missing_ok=True)
        self.clear_apt_lists()
        unsigned=self.apt("update",check=False,log="reject-unsigned-release")
        self.result("reject_unsigned_release_metadata",unsigned.returncode!=0,f"apt_exit={unsigned.returncode}")
        self.sign_repo(wrong=True)
        self.clear_apt_lists()
        invalid=self.apt("update",check=False,log="reject-invalid-signature")
        self.result("reject_invalid_signature",invalid.returncode!=0,f"apt_exit={invalid.returncode}")

        # A validly signed index must not make altered archive bytes acceptable.
        self.package("tamper-fixture","1.0",files={"usr/share/g2/tamper-fixture":"original\\n"})
        self.sign_repo(); self.apt("update",log="update-tamper-archive")
        archive=self.repo/"pool/main/tamper-fixture_1.0_all.deb"
        archive_bytes=archive.read_bytes()
        archive.write_bytes(archive_bytes[:-1] + bytes([archive_bytes[-1] ^ 0x01]))
        tampered=self.apt("install","-y","tamper-fixture=1.0",check=False,log="reject-tampered-archive")
        not_installed=self.version("tamper-fixture")==""
        self.result("reject_tampered_archive_bytes",tampered.returncode!=0 and not_installed,
                    f"apt_exit={tampered.returncode}; package_absent={not_installed}")
        archive.write_bytes(archive_bytes)

        # Exercise a failure during dpkg's unpack phase, then recover with a
        # corrected fixture archive in the same disposable dpkg database.
        self.package("unpack-fixture","1.0",preinst="#!/bin/sh\\nexit 42\\n")
        broken_archive=self.repo/"pool/main/unpack-fixture_1.0_all.deb"
        first_unpack=self.cmd(["dpkg","--root",str(self.root),"--admindir",str(self.root/"var/lib/dpkg"),
            "--log",str(self.root/"var/log/dpkg.log"),"--force-script-chrootless","--unpack",str(broken_archive)],
            check=False,log="interrupted-unpack")
        failed_state=self.cmd(["dpkg-query","--admindir",str(self.root/"var/lib/dpkg"),"-W",
            "-f=$"+"{Status}","unpack-fixture"],check=False).stdout.strip()
        self.package("unpack-fixture","1.0",files={"usr/share/g2/unpack-fixture":"recovered\\n"})
        repaired_archive=self.repo/"pool/main/unpack-fixture_1.0_all.deb"
        second_unpack=self.cmd(["dpkg","--root",str(self.root),"--admindir",str(self.root/"var/lib/dpkg"),
            "--log",str(self.root/"var/log/dpkg.log"),"--force-script-chrootless","--unpack",str(repaired_archive)],
            check=False,log="retry-unpack")
        configure=self.cmd(["dpkg","--root",str(self.root),"--admindir",str(self.root/"var/lib/dpkg"),
            "--log",str(self.root/"var/log/dpkg.log"),"--force-script-chrootless","--configure","unpack-fixture"],
            check=False,log="configure-after-unpack")
        recovered=self.version("unpack-fixture")=="1.0" and (self.root/"usr/share/g2/unpack-fixture").is_file()
        self.result("interrupted_unpack_recovery",first_unpack.returncode!=0 and second_unpack.returncode==0
                    and configure.returncode==0 and recovered,
                    f"initial_exit={first_unpack.returncode}; initial_status={failed_state}; retry_exit={second_unpack.returncode}; configure_exit={configure.returncode}; recovered={recovered}")

    def write_report(self):
        report={"schema":1,"result":"PASS" if self.results and all(x["result"]=="PASS" for x in self.results) else "FAIL",
                "isolation":{"temporary_dpkg_root":True,"local_file_repository":True,
                             "ephemeral_signing_keys":True,"android_device_access":False,
                             "host_dpkg_database_access":False},
                "tests":self.results}
        self.report.parent.mkdir(parents=True,exist_ok=True); self.report.write_text(json.dumps(report,indent=2)+"\n")
        print(json.dumps(report,indent=2))

def main():
    parser=argparse.ArgumentParser(); parser.add_argument("--report",type=Path,default=Path("g2-lifecycle-report.json"))
    args=parser.parse_args()
    missing=[x for x in TOOLS if not shutil.which(x)]
    if missing: raise SystemExit("Missing tools: "+", ".join(missing))
    if os.geteuid()!=0: raise SystemExit("Run only in disposable CI as root; never on the CZ phone.")
    with tempfile.TemporaryDirectory(prefix="cz-g2-apt-") as tmp:
        test=TestRoot(Path(tmp),args.report)
        try: test.run()
        except Exception as exc:
            test.result("harness_execution",False,str(exc)); test.write_report(); raise
        test.write_report()
        return 0 if all(x["result"]=="PASS" for x in test.results) else 1
if __name__=="__main__": raise SystemExit(main())

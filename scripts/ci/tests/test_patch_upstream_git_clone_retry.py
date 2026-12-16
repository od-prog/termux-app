import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from patch_upstream_git_clone_retry import (
    ANCHOR,
    CLONE_ANCHOR,
    main,
    patch_git_source_text,
    patch_package_source_text,
    patch_package_tree,
    patch_text,
)


def upstream_source():
    return '''termux_git_clone_src() {
\tlocal TMP_CHECKOUT="$TERMUX_PKG_CACHEDIR/tmp-checkout"
\tlocal TMP_CHECKOUT_VERSION="$TERMUX_PKG_CACHEDIR/tmp-checkout-version"
\tlocal termux_pkg_srcurl="${TERMUX_PKG_SRCURL:4}"
\tlocal -a termux_pkg_branch_flags=()
\t\trm -rf "$TMP_CHECKOUT"
\t\tgit clone \\
\t\t\t--depth 1 \\
\t\t\t"${termux_pkg_branch_flags[@]}" \\
\t\t\t"$termux_pkg_srcurl" \\
\t\t\t"$TMP_CHECKOUT"
}
'''


def git_package_source():
    return '''TERMUX_PKG_VERSION="2.56.1"
TERMUX_PKG_SRCURL="https://mirrors.kernel.org/pub/software/scm/git/git-${TERMUX_PKG_VERSION}.tar.xz"
TERMUX_PKG_SHA256=f0b0bf89264b9bd2e1c640363e7529643989da76281600473c50745cd34a607f
'''


class GitCloneRetryPatchTests(unittest.TestCase):
    def test_adds_four_bounded_attempts_and_backoff(self):
        patched = patch_text(upstream_source())
        self.assertIn("local clone_max_attempts=4", patched)
        self.assertIn("local clone_delay=2", patched)
        self.assertIn("clone_delay=$((clone_delay * 2))", patched)
        self.assertIn("Transient Git source-fetch failure", patched)
        self.assertIn("HTTP (429|500|502|503|504)", patched)
        self.assertIn('return "$clone_status"', patched)
        self.assertIn('"$termux_pkg_srcurl"', patched)
        self.assertIn('"$TMP_CHECKOUT"', patched)

    def test_does_not_retry_permanent_git_errors(self):
        patched = patch_text(upstream_source())
        self.assertIn("if (( clone_attempt >= clone_max_attempts )) || ! grep -Eiq", patched)
        self.assertIn("return \"$clone_status\"", patched)

    def test_refuses_upstream_source_drift(self):
        with self.assertRaises(SystemExit):
            patch_text("termux_git_clone_src() {}")

    def test_refuses_double_patch(self):
        patched = patch_text(upstream_source())
        with self.assertRaises(SystemExit):
            patch_text(patched)

    def test_pins_git_source_to_canonical_kernel_mirror(self):
        patched = patch_git_source_text(git_package_source())
        self.assertIn('TERMUX_PKG_SRCURL="https://www.kernel.org/pub/software/scm/git/git-${TERMUX_PKG_VERSION}.tar.xz"', patched)
        self.assertNotIn("mirrors.kernel.org", patched)
        self.assertIn("TERMUX_PKG_SHA256=f0b0bf89264b9bd2e1c640363e7529643989da76281600473c50745cd34a607f", patched)

    def test_git_source_patch_refuses_drift(self):
        with self.assertRaises(SystemExit):
            patch_git_source_text('TERMUX_PKG_SRCURL="https://example.invalid/git.tar.xz"\n')

    def test_git_source_patch_refuses_double_patch(self):
        patched = patch_git_source_text(git_package_source())
        with self.assertRaises(SystemExit):
            patch_git_source_text(patched)

    def test_rewrites_gnu_and_sourceware_mirrors_and_preserves_hashes(self):
        source = '''TERMUX_PKG_SRCURL="https://mirrors.kernel.org/gnu/gzip/gzip-${TERMUX_PKG_VERSION}.tar.xz"
TERMUX_PKG_SHA256=9aa0cc780dec156b8282844833b342ab7cb08c25d2cd9a1869cdd0df31deff48
LVM_SRCURL="https://mirrors.kernel.org/sourceware/lvm2/releases/LVM2.${TERMUX_PKG_VERSION}.tgz"
HTTP_SRCURL="http://mirrors.kernel.org/gnu/barcode/barcode-$TERMUX_PKG_VERSION.tar.xz"
'''
        patched = patch_package_source_text(source)
        self.assertIn('https://ftp.gnu.org/gnu/gzip/gzip-${TERMUX_PKG_VERSION}.tar.xz', patched)
        self.assertIn('https://mirrors.edge.kernel.org/sourceware/lvm2/releases/LVM2.${TERMUX_PKG_VERSION}.tgz', patched)
        self.assertIn('https://ftp.gnu.org/gnu/barcode/barcode-$TERMUX_PKG_VERSION.tar.xz', patched)
        self.assertNotIn("mirrors.kernel.org", patched)
        self.assertIn("TERMUX_PKG_SHA256=9aa0cc780dec156b8282844833b342ab7cb08c25d2cd9a1869cdd0df31deff48", patched)

    def test_patches_package_tree_across_package_roots(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            gzip = base / "packages/gzip/build.sh"
            lvm = base / "root-packages/lvm2/build.sh"
            emacs = base / "x11-packages/emacs/build.sh"
            untouched = base / "packages/other/build.sh"
            for path, url in ((gzip, "https://mirrors.kernel.org/gnu/gzip/gzip-1.15.tar.xz"), (lvm, "https://mirrors.kernel.org/sourceware/lvm2/releases/LVM2.tgz"), (emacs, "https://mirrors.kernel.org/gnu/emacs/emacs-30.2.tar.xz")):
                path.parent.mkdir(parents=True)
                path.write_text(f'TERMUX_PKG_SRCURL="{url}"\n', encoding="utf-8")
            untouched.parent.mkdir(parents=True)
            untouched.write_text('TERMUX_PKG_SRCURL="https://example.invalid/source.tar.xz"\n', encoding="utf-8")
            patched = patch_package_tree(base)
            self.assertEqual(sorted(p.relative_to(base).as_posix() for p in patched), ["packages/gzip/build.sh", "root-packages/lvm2/build.sh", "x11-packages/emacs/build.sh"])
            self.assertIn("ftp.gnu.org/gnu/gzip", gzip.read_text(encoding="utf-8"))
            self.assertIn("mirrors.edge.kernel.org/sourceware/lvm2", lvm.read_text(encoding="utf-8"))
            self.assertIn("ftp.gnu.org/gnu/emacs", emacs.read_text(encoding="utf-8"))
            self.assertEqual(untouched.read_text(encoding="utf-8"), 'TERMUX_PKG_SRCURL="https://example.invalid/source.tar.xz"\n')

    def test_package_tree_rejects_unsupported_kernel_mirror_srcurl(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            build = base / "packages/bad/build.sh"
            build.parent.mkdir(parents=True)
            build.write_text('TERMUX_PKG_SRCURL="https://mirrors.kernel.org/debian/pool/main/d/dpkg/dpkg.tar.xz"\n', encoding="utf-8")
            with self.assertRaises(SystemExit):
                patch_package_tree(base)

    def test_main_patches_git_clone_script_and_package_mirrors(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            clone_script = base / "termux_git_clone_src.sh"
            clone_script.write_text(ANCHOR + CLONE_ANCHOR + "}\n", encoding="utf-8")
            git_build = base / "packages/git/build.sh"
            git_build.parent.mkdir(parents=True)
            git_build.write_text(git_package_source(), encoding="utf-8")
            gzip_build = base / "packages/gzip/build.sh"
            gzip_build.parent.mkdir(parents=True)
            gzip_build.write_text('TERMUX_PKG_SRCURL="https://mirrors.kernel.org/gnu/gzip/gzip-1.15.tar.xz"\n', encoding="utf-8")
            old_cwd = os.getcwd()
            try:
                os.chdir(base)
                with mock.patch.object(sys, "argv", ["script", str(clone_script)]), contextlib.redirect_stdout(io.StringIO()) as out:
                    main()
            finally:
                os.chdir(old_cwd)
            self.assertIn("clone_max_attempts=4", clone_script.read_text(encoding="utf-8"))
            self.assertIn("https://www.kernel.org/pub/software/scm/git/git-${TERMUX_PKG_VERSION}.tar.xz", git_build.read_text(encoding="utf-8"))
            self.assertIn("https://ftp.gnu.org/gnu/gzip/gzip-1.15.tar.xz", gzip_build.read_text(encoding="utf-8"))
            self.assertIn("Patched pinned package source mirrors: 2", out.getvalue())


if __name__ == "__main__":
    unittest.main()

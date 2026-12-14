"""Collect shared modules into the self-contained application distribution."""

from runpy import run_path

from setuptools import setup
from setuptools.command.build_py import build_py


# Read the same source map as a checkout, without importing the application.
sources = run_path("govee_h6870/_workspace.py")["SOURCES"]


class BundleModules(build_py):
    def find_package_modules(self, package, package_dir):
        modules = super().find_package_modules(package, package_dir)
        for folder, marker in sources.get(package, ()):
            # Complete packages use the package-dir entries in pyproject.toml.
            if "/" in marker:
                continue
            for path in sorted(folder.glob("*.py")):
                if path.stem not in {"__init__", "_installation", "protocol", "_bindings"}:
                    modules.append((package, path.stem, str(path)))
        return modules


setup(cmdclass={"build_py": BundleModules})

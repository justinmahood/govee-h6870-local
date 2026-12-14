"""Collect shared modules into the self-contained application distribution."""

from runpy import run_path

from setuptools import setup
from setuptools.command.build_py import build_py


# Read the checkout's source map without importing the application.
workspace = run_path("govee_h6870/_workspace.py")


class BundleModules(build_py):
    def find_package_modules(self, package, package_dir):
        modules = super().find_package_modules(package, package_dir)
        source = workspace["SHARED_MODULES"].get(package)
        if source is None:
            return modules
        if not source.is_dir():
            raise FileNotFoundError(f"Missing shared sources for {package} in {source}")

        # Match checkout lookup order. Local modules and complete subpackages
        # take precedence over the standalone project's import adapters.
        local = {name for _, name, _ in modules}
        packages = self.packages or ()
        for path in sorted(source.glob("*.py")):
            if path.stem not in local and f"{package}.{path.stem}" not in packages:
                modules.append((package, path.stem, str(path)))
        return modules


setup(package_dir=workspace["PACKAGE_DIRS"], cmdclass={"build_py": BundleModules})

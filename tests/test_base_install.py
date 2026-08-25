from __future__ import annotations

from email.parser import Parser
from importlib.metadata import Distribution, distribution
import re
import shutil
import site
import subprocess
import sys
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from packaging.requirements import Requirement
from packaging.tags import parse_tag, sys_tags


def _run(argv: list[str], *, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        cwd=cwd,
        capture_output=True,
        check=False,
        text=True,
        timeout=120,
    )


def _wheel_requirements(wheel: Path) -> tuple[Requirement, ...]:
    with ZipFile(wheel) as archive:
        metadata_path = next(
            name for name in archive.namelist() if name.endswith(".dist-info/METADATA")
        )
        metadata = Parser().parsestr(archive.read(metadata_path).decode("utf-8"))
    return tuple(Requirement(value) for value in metadata.get_all("Requires-Dist", ()))


def _enabled(requirement: Requirement) -> bool:
    return requirement.marker is None or requirement.marker.evaluate({"extra": ""})


def _dependency_closure(
    requirements: tuple[Requirement, ...],
) -> tuple[Distribution, ...]:
    pending = [
        requirement.name for requirement in requirements if _enabled(requirement)
    ]
    resolved: dict[str, Distribution] = {}
    while pending:
        name = pending.pop()
        key = re.sub(r"[-_.]+", "-", name).lower()
        if key in resolved:
            continue
        package = distribution(name)
        resolved[key] = package
        for value in package.requires or ():
            requirement = Requirement(value)
            if _enabled(requirement):
                pending.append(requirement.name)
    return tuple(resolved[key] for key in sorted(resolved))


def _repack_installed_distribution(package: Distribution, wheelhouse: Path) -> Path:
    wheel_metadata = package.read_text("WHEEL")
    assert wheel_metadata is not None
    compatible = set(sys_tags())
    raw_tags = [
        line.removeprefix("Tag:").strip()
        for line in wheel_metadata.splitlines()
        if line.startswith("Tag:")
    ]
    tag = next(raw for raw in raw_tags if parse_tag(raw) & compatible)
    name = re.sub(r"[-_.]+", "_", package.metadata["Name"])
    version = package.version.replace("-", "_")
    wheel = wheelhouse / f"{name}-{version}-{tag}.whl"
    site_packages = next(
        Path(value).resolve()
        for value in site.getsitepackages()
        if Path(value).name == "site-packages"
    )
    with ZipFile(wheel, "w", compression=ZIP_DEFLATED) as archive:
        for installed_file in package.files or ():
            source = Path(package.locate_file(installed_file)).resolve()
            try:
                relative = source.relative_to(site_packages)
            except ValueError:
                continue
            if source.is_file():
                archive.write(source, relative.as_posix())
    return wheel


def test_wheel_base_install_imports_central_repository_without_extras(
    tmp_path: Path,
) -> None:
    """Break caught: the base wheel imports a dependency declared only by an extra."""
    project_root = Path(__file__).resolve().parents[1]
    uv = shutil.which("uv")
    assert uv is not None
    wheel_dir = tmp_path / "wheel"
    build = _run(
        [uv, "build", "--wheel", "--offline", "--out-dir", str(wheel_dir)],
        cwd=project_root,
    )
    assert build.returncode == 0, build.stderr
    wheels = tuple(wheel_dir.glob("bewerbung-*.whl"))
    assert len(wheels) == 1
    requirements = _wheel_requirements(wheels[0])
    wheelhouse = tmp_path / "wheelhouse"
    wheelhouse.mkdir()
    for package in _dependency_closure(requirements):
        _repack_installed_distribution(package, wheelhouse)

    environment = tmp_path / "base-environment"
    created = _run(
        [uv, "venv", "--python", sys.executable, str(environment)],
        cwd=project_root,
    )
    assert created.returncode == 0, created.stderr
    python = environment / (
        "Scripts/python.exe" if sys.platform == "win32" else "bin/python"
    )
    installed = _run(
        [
            uv,
            "pip",
            "install",
            "--python",
            str(python),
            "--offline",
            "--find-links",
            str(wheelhouse),
            str(wheels[0]),
        ],
        cwd=project_root,
    )
    assert installed.returncode == 0, installed.stderr

    smoke = _run(
        [
            str(python),
            "-I",
            "-c",
            (
                "import importlib.util; "
                "from bewerbung.control.cli import main as control_main; "
                "from bewerbung.zentrale.datenbank import ZentraleRepository; "
                "from bewerbung.control.contracts import ProcessingPublicationPermit; "
                "assert callable(control_main); "
                "assert importlib.util.find_spec('fastapi') is None; "
                "assert importlib.util.find_spec('autogen_agentchat') is None; "
                "print('base-install-ok')"
            ),
        ],
        cwd=project_root,
    )
    assert smoke.returncode == 0, smoke.stderr
    assert smoke.stdout.strip() == "base-install-ok"

from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]


def test_production_requirements_exclude_test_and_source_validation_tools():
    runtime = (ROOT / "backend" / "requirements.txt").read_text(encoding="utf-8").lower()
    excluded = ("pytest", "pytest-asyncio", "pytest-timeout", "aiosqlite", "pyproj", "aiofiles")
    for package in excluded:
        assert not any(line.strip().startswith(package) for line in runtime.splitlines())

    dev = (ROOT / "backend" / "requirements-dev.txt").read_text(encoding="utf-8").lower()
    for package in ("pytest", "pytest-asyncio", "pytest-timeout", "aiosqlite"):
        assert any(line.strip().startswith(package + ">=") for line in dev.splitlines())

    developer = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert "-r backend/requirements.txt" in developer
    assert "-r backend/requirements-dev.txt" in developer
    assert "-r scripts/requirements-gis.txt" in developer


def test_docker_image_uses_runtime_requirements_and_omits_development_files():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")
    assert "pip install -r /app/backend/requirements.txt" in dockerfile
    assert "pip install -r /app/requirements.txt" not in dockerfile
    assert "backend/tests" in dockerignore.splitlines()
    assert "backend/requirements-dev.txt" in dockerignore.splitlines()

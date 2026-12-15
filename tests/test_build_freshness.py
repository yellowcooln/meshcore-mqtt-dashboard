"""Check the real pins and maintenance boundaries, not a fixed release number."""
from pathlib import Path
import re

import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_scheduled_updates_cover_build_tools_and_application():
  config = yaml.safe_load((ROOT / ".github/dependabot.yml").read_text())
  entries = {row["package-ecosystem"]: row for row in config["updates"]}
  assert set(entries) == {"pip", "docker", "npm", "github-actions"}
  for row in entries.values():
    assert row["target-branch"] == "dev"
    assert row["schedule"]["interval"] == "daily"
    assert row["cooldown"]["default-days"] == 3
  assert set(entries["pip"]["directories"]) == {"/", "/backend"}
  rules = {r["dependency-name"]: set(r["update-types"]) for r in entries["docker"]["ignore"]}
  assert rules["node"] == {"version-update:semver-major"}
  assert rules["python"] == {"version-update:semver-major", "version-update:semver-minor"}


def test_production_and_ci_refresh_the_same_supported_runtime():
  docker = (ROOT / "backend/Dockerfile").read_text()
  ci = (ROOT / ".github/workflows/tests.yml").read_text()
  node = (ROOT / ".nvmrc").read_text().strip()
  assert f"FROM node:{node}-trixie-slim " in docker
  assert re.search(r"FROM python:3\.15\.\d+-slim-trixie", docker)
  assert "apt-get upgrade -y" in docker
  assert "pip==" not in docker and "-r requirements-build.txt" in docker
  assert re.search(r"^pip==[0-9.]+$", (ROOT / "backend/requirements-build.txt").read_text(), re.M)
  assert "-r backend/requirements-build.txt" in ci
  assert "docker build --pull --no-cache" in ci
  publisher = yaml.safe_load((ROOT / ".github/workflows/docker-publish.yml").read_text())
  build, = [s["with"] for s in publisher["jobs"]["docker"]["steps"]
            if s.get("uses", "").startswith("docker/build-push-action@")]
  assert build["pull"] is True and build["no-cache"] is True
  assert "github.event_name != 'pull_request'" in build["push"]

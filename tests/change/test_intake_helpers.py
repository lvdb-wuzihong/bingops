"""变更接单增强的纯逻辑单测：镜像版本解析 / 文件类型推断 / 轻量建单入参。"""

from __future__ import annotations

from bingops.schemas.change.request import ChangeCreate
from bingops.services.change.app_version_service import (
    choose_current_version,
    extract_image_tag,
    infer_workload_env,
    parse_image,
)
from bingops.services.change.diff_service import infer_file_kind


def test_extract_image_tag_normal() -> None:
    image = "us-west1-docker.pkg.dev/povison-pord/povison/app-gateway-prod:v1.0.0"
    parsed = parse_image(image)
    assert parsed.tag == "v1.0.0"
    assert parsed.repository.endswith("app-gateway-prod")
    assert extract_image_tag(image) == "v1.0.0"


def test_extract_image_tag_registry_port() -> None:
    image = "registry.example.com:5000/povison/app-gateway-prod:1.2.3"
    assert extract_image_tag(image) == "1.2.3"


def test_extract_image_tag_digest_or_none() -> None:
    digest = (
        "us-west1-docker.pkg.dev/povison-pord/povison/app-gateway-prod"
        "@sha256:abcdef123456"
    )
    assert extract_image_tag(digest) is None
    no_tag = "us-west1-docker.pkg.dev/povison-pord/povison/app-gateway-prod"
    assert extract_image_tag(no_tag) is None
    assert extract_image_tag("") is None


def test_infer_file_kind() -> None:
    assert infer_file_kind("db/migration/V1__init.sql") == "schema"
    assert infer_file_kind("src/main/resources/application-prod.yml") == "config"
    assert infer_file_kind("src/main/java/App.java") == "code"
    assert infer_file_kind("README.md") == "other"


def test_infer_workload_env() -> None:
    assert infer_workload_env("tms-api-test", "testing", set()) == ("test", "namespace")
    assert infer_workload_env("tms-api-prod", "production", set()) == ("prod", "namespace")
    assert infer_workload_env("app", "default", {"prod"}) == ("prod", "tag")
    assert infer_workload_env("app", "default", set()) == (None, None)


def test_choose_current_version_ambiguous_envs() -> None:
    workloads = [
        {"tag": "test", "env": "test"},
        {"tag": "master", "env": "prod"},
    ]
    tag, resolved, reason = choose_current_version(workloads)
    assert tag is None
    assert resolved is False
    assert reason == "multiple_environments"


def test_choose_current_version_single_env_or_tag() -> None:
    assert choose_current_version([{"tag": "v1.0.0", "env": "prod"}]) == (
        "v1.0.0", True, "resolved",
    )
    assert choose_current_version([{"tag": None, "env": "prod"}]) == (
        None, False, "no_image_tag",
    )


def test_change_create_lightweight_defaults() -> None:
    payload = ChangeCreate(primary_business_app_id=3, code_ref="v1.0.1")
    assert payload.title is None
    assert payload.previous_code_ref == ""
    assert payload.primary_business_app_id == 3
    assert payload.code_ref == "v1.0.1"
    assert payload.files == []

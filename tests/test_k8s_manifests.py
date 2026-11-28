"""The manifests must agree with the application and the Dockerfile. A typo in a probe path or a port would
otherwise show up only as a pod that never becomes ready."""

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
K8S = ROOT / "k8s"


def load(name):
    return yaml.safe_load((K8S / name).read_text())


@pytest.fixture(scope="module")
def container():
    return load("deployment.yaml")["spec"]["template"]["spec"]["containers"][0]


def test_every_manifest_is_listed_in_the_kustomization():
    listed = set(load("kustomization.yaml")["resources"])
    on_disk = {p.name for p in K8S.glob("*.yaml") if p.name != "kustomization.yaml"}
    assert listed == on_disk


def test_probes_use_a_route_the_app_really_has(container):
    app_source = (ROOT / "main.py").read_text()
    for probe in ("startupProbe", "readinessProbe", "livenessProbe"):
        path = container[probe]["httpGet"]["path"]
        route = rf'@app\.get\("{re.escape(path)}"\)'
        assert re.search(route, app_source), f"{probe} uses unknown route {path}"


def test_container_port_matches_the_dockerfile_and_the_service(container):
    expose = re.search(r"^EXPOSE (\d+)", (ROOT / "Dockerfile").read_text(), re.M).group(1)
    assert str(container["ports"][0]["containerPort"]) == expose
    service_port = load("service.yaml")["spec"]["ports"][0]
    assert service_port["targetPort"] == container["ports"][0]["name"]


def test_pod_runs_as_the_non_root_user_of_the_image(container):
    pod = load("deployment.yaml")["spec"]["template"]["spec"]
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert pod["securityContext"]["runAsUser"] == 1000
    assert "USER appuser" in (ROOT / "Dockerfile").read_text()
    sc = container["securityContext"]
    assert sc["allowPrivilegeEscalation"] is False and sc["readOnlyRootFilesystem"] is True
    assert sc["capabilities"]["drop"] == ["ALL"]


def test_resources_are_bounded(container):
    assert "memory" in container["resources"]["limits"]
    assert {"cpu", "memory"} <= set(container["resources"]["requests"])


def test_selectors_and_labels_agree():
    dep, svc, pdb = load("deployment.yaml"), load("service.yaml"), load("pdb.yaml")
    labels = dep["spec"]["template"]["metadata"]["labels"]
    assert dep["spec"]["selector"]["matchLabels"].items() <= labels.items()
    assert svc["spec"]["selector"].items() <= labels.items()
    assert pdb["spec"]["selector"]["matchLabels"].items() <= labels.items()


def test_rollout_never_drops_below_the_desired_count():
    dep = load("deployment.yaml")
    assert dep["spec"]["strategy"]["rollingUpdate"]["maxUnavailable"] == 0


def test_autoscaler_targets_the_deployment_and_respects_the_pdb():
    hpa, dep, pdb = load("hpa.yaml"), load("deployment.yaml"), load("pdb.yaml")
    assert hpa["spec"]["scaleTargetRef"]["name"] == dep["metadata"]["name"]
    assert hpa["spec"]["minReplicas"] >= pdb["spec"]["minAvailable"] + 1  # a drain can still evict one pod


def test_kustomize_image_name_matches_the_deployment(container):
    image = container["image"].split(":")[0]
    assert load("kustomization.yaml")["images"][0]["name"] == image


def test_ci_can_stamp_the_commit_into_the_deployment():
    # the pipeline does a sed on this exact line; if the manifest changes shape, the proof of version breaks
    assert 'value: "dev"' in (K8S / "deployment.yaml").read_text()

"""Report the active proxy's browser auth mechanism without exporting configuration."""
import json
import re
import shutil
import subprocess


def inspect_nginx(command):
    if not command:
        return {"available": False}
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=8, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return {"available": False}
    if result.returncode != 0:
        return {"available": False}
    config = result.stdout
    basic_scopes = [scope for scope in re.split(r"[{}]", config)
                    if re.search(r"""(?m)^\s*auth_basic\s+["']Browser Access["']\s*;""", scope)]
    return {
        "available": True,
        "browser_access_basic_realm": bool(basic_scopes),
        "browser_access_uses_password_file": any(
            re.search(r"(?m)^\s*auth_basic_user_file\s+[^;]+;", scope) for scope in basic_scopes
        ),
        "browser_location_configured": bool(re.search(r"(?m)^\s*location\s+(?:=\s+)?/browser(?:/|\b)", config)),
    }


if __name__ == "__main__":
    nginx = shutil.which("nginx")
    print(json.dumps({"browser_access_gate": {
        "host_nginx": inspect_nginx([nginx, "-T"] if nginx else None),
        "compose_proxy": inspect_nginx(["docker", "exec", "dy-dashboard-proxy-1", "nginx", "-T"]),
    }}, sort_keys=True))

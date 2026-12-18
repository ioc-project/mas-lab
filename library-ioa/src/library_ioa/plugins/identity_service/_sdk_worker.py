#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""One Identity Service SDK call in a child process. ``python -I _sdk_worker.py <op>``: JSON on stdin, JSON on stdout.

Runs under an interpreter that has ``agntcy-identity-service-sdk``; imports nothing of this library.
"""

import json
import sys


def main() -> None:
    op = sys.argv[1]
    request = json.load(sys.stdin)
    args = request["args"]
    from identityservice.sdk import IdentityServiceSdk

    sdk = IdentityServiceSdk(api_key=request["api_key"])
    if op == "app_names":
        from agntcy.identity.service.v1alpha1.app_service_pb2 import ListAppsRequest

        names, page = [], None
        while True:
            req = ListAppsRequest(size=200) if page is None else ListAppsRequest(size=200, page=page)
            resp = sdk.get_app_service().ListApps(req)
            names.extend(app.name for app in resp.apps)
            if not resp.pagination.has_next_page:
                break
            page = resp.pagination.next_page
        out = names
    elif op == "create_app":
        from agntcy.identity.service.v1alpha1.app_pb2 import APP_TYPE_AGENT_A2A, App
        from agntcy.identity.service.v1alpha1.app_service_pb2 import CreateAppRequest

        name = args["name"]
        app = sdk.get_app_service().CreateApp(
            CreateAppRequest(app=App(name=name, type=APP_TYPE_AGENT_A2A, description=args["description"] or name))
        )
        out = str(app.api_key)
    elif op == "issue_badge":
        sdk.issue_badge(args["card_url"])
        out = True
    else:
        raise SystemExit(f"unknown op {op!r}")
    json.dump(out, sys.stdout)


if __name__ == "__main__":
    main()

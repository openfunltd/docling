"""Check the generated report's tab state offline. Requires Node.js and lxml."""

import argparse
import json
import shutil
import subprocess
from pathlib import Path

from lxml import html


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--node", default="node")
    args = parser.parse_args()
    node = shutil.which(args.node)
    if node is None:
        raise SystemExit("Node.js was not found")
    document = html.fromstring(
        (args.output / "report.html").read_text(encoding="utf-8")
    )
    payload = {"script": document.xpath("//script")[0].text, "cards": []}
    for card in document.xpath('//section[contains(@class,"case-comparison")]'):
        select = card.xpath(".//select")[0]
        versions = []
        for version in card.xpath(".//div[@data-method]"):
            versions.append(
                {
                    "method": version.get("data-method"),
                    "hidden": version.get("hidden") is not None,
                    "panels": [
                        {
                            "view": panel.get("data-view"),
                            "id": panel.get("id"),
                            "hidden": panel.get("hidden") is not None,
                        }
                        for panel in version.xpath('./div[@role="tabpanel"]')
                    ],
                }
            )
        payload["cards"].append(
            {
                "id": card.get("data-case"),
                "selected": select.get("data-default-method"),
                "versions": versions,
                "tabs": [
                    {"view": tab.get("data-view"), "id": tab.get("id")}
                    for tab in card.xpath('.//button[@role="tab"]')
                ],
            }
        )
    payload_path = args.output / "ui-payload.json"
    payload_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    result = subprocess.run(
        [node, str(Path(__file__).with_name("check_tabs.js")), str(payload_path)],
        check=True,
        capture_output=True,
        text=True,
    )
    (args.output / "ui-verification.json").write_text(result.stdout, encoding="utf-8")
    print(result.stdout)


if __name__ == "__main__":
    main()

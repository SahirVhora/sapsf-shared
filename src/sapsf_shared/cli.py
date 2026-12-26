"""Command-line entry point for shared SAP SuccessFactors tooling."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from sapsf_shared.exceptions import SFConfigError
from sapsf_shared.snapshot import SnapshotStore, parse_only


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sf", description="SAP SuccessFactors toolkit")
    parser.add_argument("--root", type=Path, default=None, help="Override ~/.sf-toolkit root")
    subparsers = parser.add_subparsers(dest="command", required=True)

    snapshot = subparsers.add_parser("snapshot", help="Manage local tenant snapshots")
    snapshot_sub = snapshot.add_subparsers(dest="snapshot_command", required=True)

    pull = snapshot_sub.add_parser("pull", help="Create a local snapshot")
    pull.add_argument("--tenant", required=True, help="Tenant alias")
    pull.add_argument("--from-dir", type=Path, help="Directory containing <collection>.json files")
    pull.add_argument("--only", help="Comma-separated collections, e.g. metadata,picklists")

    list_cmd = snapshot_sub.add_parser("list", help="List snapshots")
    list_cmd.add_argument("--tenant", help="Filter by tenant alias")

    show = snapshot_sub.add_parser("show", help="Show one snapshot manifest")
    show.add_argument("snapshot_id")

    diff = snapshot_sub.add_parser("diff", help="Diff two snapshots")
    diff.add_argument("left")
    diff.add_argument("right")

    studio = subparsers.add_parser("studio", help="Launch the SAP SF Studio local hub")
    studio.add_argument("--port", type=int, default=5000, help="Loopback port (default: 5000)")
    studio.add_argument(
        "--sapsf-root",
        type=Path,
        default=None,
        help="Path to the sapsf/ workspace root containing flagship repos",
    )
    studio.add_argument("--no-browser", action="store_true", help="Do not open a browser window")

    pack = subparsers.add_parser(
        "pack", help="Build 4-artifact client engagement packs from sapsf-assurance/v1 JSON"
    )
    pack_sub = pack.add_subparsers(dest="pack_command", required=True)
    pack_build = pack_sub.add_parser("build", help="Generate Engagement Pack ZIP / HTML / XLSX")
    pack_build.add_argument("assurance_json", type=Path, help="Input sapsf-assurance/v1 JSON")
    pack_build.add_argument("--out", type=Path, required=True, help="Output .zip, .html, or .xlsx")
    pack_build.add_argument("--subtitle", default="", help="Optional dossier subtitle")

    doctor = subparsers.add_parser("doctor", help="Check Studio prerequisites and tool health")
    doctor.add_argument("--json", action="store_true", help="Emit JSON output")
    doctor.add_argument("--sapsf-root", type=Path, default=None, help="Override sapsf/ root path")
    doctor.add_argument("--check-ports", action="store_true", help="Probe loopback ports")

    demo = subparsers.add_parser(
        "demo", help="Generate a synthetic 4-artifact Client Engagement Pack"
    )
    demo.add_argument(
        "--out-dir",
        type=Path,
        default=Path("sapsf-demo-pack"),
        help="Output directory (default: ./sapsf-demo-pack)",
    )

    args = parser.parse_args(argv)

    try:
        if args.command == "studio":
            return _studio_main(args)
        if args.command == "pack":
            return _pack_main(args)
        if args.command == "doctor":
            return _doctor_main(args)
        if args.command == "demo":
            return _demo_main(args)
        store = SnapshotStore(args.root)
        if args.command == "snapshot":
            return _snapshot_main(args, store)
    except SFConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 1


def _doctor_main(args: argparse.Namespace) -> int:
    from sapsf_shared.doctor import format_doctor_text, run_doctor

    report = run_doctor(sapsf_root=args.sapsf_root, check_ports=args.check_ports)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(format_doctor_text(report))
    return 0 if report["ok"] else 1


def _demo_main(args: argparse.Namespace) -> int:
    from sapsf_shared.reporting import build_engagement_pack, sample_assurance_document

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    doc = sample_assurance_document()
    pack = build_engagement_pack(doc, subtitle="Synthetic Wave 2 Demo Pack")

    zip_path = out_dir / "demo_engagement_pack.zip"
    html_path = out_dir / "executive-dossier.html"
    xlsx_path = out_dir / "action-workbook.xlsx"
    json_path = out_dir / "assurance.sapsf-v1.json"
    manifest_path = out_dir / "manifest.json"

    zip_path.write_bytes(pack.zip_bytes)
    html_path.write_text(pack.dossier_html, encoding="utf-8")
    xlsx_path.write_bytes(pack.workbook_xlsx)
    json_path.write_text(pack.assurance_json, encoding="utf-8")
    manifest_path.write_text(
        json.dumps(pack.manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    for path in (zip_path, html_path, xlsx_path, json_path, manifest_path):
        print(str(path))
    return 0


def _pack_main(args: argparse.Namespace) -> int:
    from sapsf_shared.reporting import (
        build_engagement_pack,
        render_action_workbook_xlsx,
        render_executive_dossier_html,
    )

    src = Path(args.assurance_json)
    document = json.loads(src.read_text(encoding="utf-8"))
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    suffix = out.suffix.lower()
    if suffix == ".html":
        out.write_text(
            render_executive_dossier_html(document, subtitle=args.subtitle, standalone=True),
            encoding="utf-8",
        )
    elif suffix == ".xlsx":
        out.write_bytes(render_action_workbook_xlsx(document))
    else:
        pack = build_engagement_pack(document, subtitle=args.subtitle)
        out.write_bytes(pack.zip_bytes)
    print(str(out))
    return 0


def _studio_main(args: argparse.Namespace) -> int:
    import webbrowser

    from sapsf_shared.ui.studio import create_studio_app
    from sapsf_shared.ui.studio_context import save_context

    url = f"http://127.0.0.1:{args.port}"
    save_context({"studio_url": url})
    app = create_studio_app(sapsf_root=args.sapsf_root, studio_port=args.port)
    if not args.no_browser:
        webbrowser.open(url)
    print(f"SAP SF Studio Hub listening on {url}")
    app.run(host="127.0.0.1", port=args.port, debug=False, use_reloader=False)
    return 0


def _snapshot_main(args: argparse.Namespace, store: SnapshotStore) -> int:
    if args.snapshot_command == "pull":
        if not args.from_dir:
            raise SFConfigError(
                "Live tenant pull is not wired yet; pass --from-dir for offline snapshot import"
            )
        ref = store.import_directory(args.tenant, args.from_dir, only=parse_only(args.only))
        print(
            json.dumps(
                {
                    "snapshot_id": ref.snapshot_id,
                    "tenant": ref.tenant,
                    "path": str(ref.path),
                    "item_count": ref.item_count,
                    "collections": list(ref.collections),
                },
                indent=2,
            )
        )
        return 0

    if args.snapshot_command == "list":
        refs = store.list_snapshots(args.tenant)
        print(
            json.dumps(
                [
                    {
                        "snapshot_id": ref.snapshot_id,
                        "tenant": ref.tenant,
                        "created_at": ref.created_at,
                        "item_count": ref.item_count,
                        "collections": list(ref.collections),
                        "path": str(ref.path),
                    }
                    for ref in refs
                ],
                indent=2,
            )
        )
        return 0

    if args.snapshot_command == "show":
        ref = store._require_snapshot(args.snapshot_id)
        print((ref.path / "manifest.json").read_text(encoding="utf-8"))
        return 0

    if args.snapshot_command == "diff":
        print(json.dumps(store.diff(args.left, args.right).to_dict(), indent=2, sort_keys=True))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())

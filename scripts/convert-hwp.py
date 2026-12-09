"""Convert an HWP 5.0 file to HWPX with python-hwpx and write a conversion report.

    convert-hwp.py INPUT.hwp OUTPUT.hwpx [--report conversion.json]

An .hwpx input is copied unchanged. Exit 0: clean conversion. Exit 1: converted, but the
report lists unconverted or dropped content (stop and show the report). Exit 2: cannot read
(password, distribution/DRM document, damaged file) or output exists.
"""
import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path
from zipfile import ZipFile, is_zipfile


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("input", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("--report", type=Path)
    cli.add_argument("--force", action="store_true", help="overwrite OUTPUT")
    a = cli.parse_args()
    if a.output.exists() and not a.force:
        cli.exit(2, f"Output already exists: {a.output}\n")
    report = {"input": str(a.input), "output": str(a.output),
              "input_sha256": hashlib.sha256(a.input.read_bytes()).hexdigest()}
    if is_zipfile(a.input):
        shutil.copyfile(a.input, a.output)
        report.update(mode="copied-hwpx", unconverted={}, dropped={})
    else:
        from hwpx.hwp5.package import convert, to_hwpx_bytes
        try:
            result = convert(a.input.read_bytes())
        except Exception as error:  # Hwp5Error carries .code (hwp5-password, hwp5-distribution, ...)
            cli.exit(2, f"Cannot convert: {getattr(error, 'code', type(error).__name__)}: {error}\n")
        a.output.write_bytes(to_hwpx_bytes(result.files))
        report.update(mode="converted-hwp5", unconverted=dict(result.report.unconverted),
                      dropped=dict(result.report.dropped))
    with ZipFile(a.output) as z:
        if z.testzip():
            cli.exit(2, "Written package is corrupt\n")
        names = z.namelist()
    report.update(output_sha256=hashlib.sha256(a.output.read_bytes()).hexdigest(),
                  sections=sum(n.startswith("Contents/section") for n in names),
                  masterpages=sum(n.startswith("Contents/masterpage") for n in names),
                  bindata=sum(n.startswith("BinData/") for n in names),
                  chart_parts=sum(n.startswith("Chart/") for n in names),
                  clean=not report["unconverted"] and not report["dropped"])
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if a.report:
        a.report.write_text(text + "\n", encoding="utf-8")
    print(text)
    sys.exit(0 if report["clean"] else 1)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Fallback applier for the RMX3388 MTP double-open fix.

The normal path is `git apply patches/bootable_recovery/0003-fix-mtp-dev-handle.patch`.
If the fox_12.1 context differs slightly, this helper checks and patches the
three exact target blocks and fails loudly if any target is missing.
"""
import re
import sys
from pathlib import Path


def _read(path):
    return path.read_text(encoding="utf-8")


def _write(path, text):
    path.write_text(text, encoding="utf-8")


def patch_mtp_dev_handle(path):
    text = _read(path)
    applied_marker = 'MTPE("cannot open %s: %s", mtp_dev_path, strerror(errno))'
    block_re = re.compile(
        r"int MtpDevHandle::start\(bool /\* ptp \*/\) \{\n"
        r"(?P<body>.*?)\n\}",
        re.DOTALL,
    )
    match = block_re.search(text)
    if not match:
        raise ValueError(f"{path}: target MtpDevHandle::start block not found")
    body = match.group("body")
    if applied_marker in body and "mFd.reset();" in body:
        pass
    else:
        if "open(mtp_dev_path, O_RDWR)" not in body or "if (mFd == -1) return -1;" not in body:
            raise ValueError(f"{path}: unexpected MtpDevHandle::start body; refusing to patch")
        new_body = (
            "\t// /dev/mtp_usb is an exclusive device node: the writer must not hold a\n"
            "\t// second handle while reopening it, or open() fails with -EBUSY.\n"
            "\tmFd.reset();\n"
            "\tmFd.reset(TEMP_FAILURE_RETRY(open(mtp_dev_path, O_RDWR)));\n"
            "\tif (mFd == -1) {\n"
            '\t\tMTPE("cannot open %s: %s", mtp_dev_path, strerror(errno));\n'
            "\t\treturn -1;\n"
            "\t}\n"
            "\treturn 0;"
        )
        text = text[:match.start("body")] + new_body + text[match.end("body"):]
    if '#include "MtpDebug.h"' not in text:
        include_anchor = '#include "MtpDevHandle.h"'
        if include_anchor not in text:
            raise ValueError(f"{path}: missing include anchor {include_anchor}")
        text = text.replace(include_anchor, '#include "MtpDebug.h"\n' + include_anchor, 1)
    _write(path, text)


def patch_mtp_server(path):
    text = _read(path)
    if "// twmtp_MtpServer::start() calls run() again" in text:
        return
    block_re = re.compile(
        r"[ \t]*int controlFd = open\(FFS_MTP_EP0, O_RDWR\);\n"
        r"[ \t]*bool ffs_ok = access\(FFS_MTP_EP0, W_OK\) == 0;\n"
        r"[ \t]*if \(ffs_ok\) \{\n"
        r"[ \t]*bool aio_compat = android::base::GetBoolProperty\(\"sys\.usb\.ffs\.aio_compat\", false\);\n"
        r"[ \t]*mHandle = aio_compat \? new MtpFfsCompatHandle\(controlFd\) : new MtpFfsHandle\(controlFd\);\n"
        r"[ \t]*mHandle->writeDescriptors\(mPtp\);\n"
        r"[ \t]*\} else \{\n"
        r"[ \t]*mHandle = new MtpDevHandle\(controlFd\);\n"
        r"[ \t]*\}",
        re.MULTILINE,
    )
    match = block_re.search(text)
    if not match:
        raise ValueError(f"{path}: FFS_MTP_EP0 fallback block not found")
    replacement = (
        "\t\t// twmtp_MtpServer::start() calls run() again, so the device node is\n"
        "\t\t// retried until the gadget function is ready."
    )
    text = text[:match.start()] + replacement + text[match.end():]
    _write(path, text)


def patch_mtp_mtp_server(path):
    text = _read(path)
    target = "controlFd = open(mtp_device, O_WRONLY);"
    fixed = "controlFd = open(mtp_device, O_RDWR);"
    if fixed in text:
        return
    if target not in text:
        raise ValueError(f"{path}: {target} not found")
    _write(path, text.replace(target, fixed, 1))


def main(argv):
    if len(argv) != 2:
        print(f"Usage: {argv[0]} <path/to/bootable/recovery>", file=sys.stderr)
        return 2
    root = Path(argv[1])
    targets = [
        (root / "mtp" / "ffs" / "MtpDevHandle.cpp", patch_mtp_dev_handle),
        (root / "mtp" / "ffs" / "MtpServer.cpp", patch_mtp_server),
        (root / "mtp" / "ffs" / "mtp_MtpServer.cpp", patch_mtp_mtp_server),
    ]
    for path, func in targets:
        if not path.is_file():
            print(f"ERROR: missing {path}", file=sys.stderr)
            return 1
        try:
            func(path)
        except Exception as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        print(f"Patched {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

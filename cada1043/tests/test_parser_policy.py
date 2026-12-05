#!/usr/bin/env python3
"""Regression tests for hand-first and pyslang-fallback parser policy."""

import os
import sys
from types import SimpleNamespace
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "src")
sys.path.insert(0, SRC)

import verilog_reader as vr  # noqa: E402


def _env(**values):
    env = {
        "CADA_NO_SLANG": values.get("CADA_NO_SLANG"),
        "CADA_USE_SLANG": values.get("CADA_USE_SLANG"),
    }
    return mock.patch.dict(
        os.environ,
        {key: value for key, value in env.items() if value is not None},
        clear=False)


def _without_parser_env():
    class ParserEnv:
        def __enter__(self):
            self.saved = {
                key: os.environ.pop(key, None)
                for key in ("CADA_NO_SLANG", "CADA_USE_SLANG")
            }

        def __exit__(self, exc_type, exc, tb):
            for key, value in self.saved.items():
                if value is not None:
                    os.environ[key] = value

    return ParserEnv()


def main():
    failures = []
    hand_design = object()
    slang_design = object()

    # Official/default execution is hand-first and never imports pyslang when
    # the contest parser accepts the input.
    with _without_parser_env(), \
            mock.patch.object(
                vr, "_parse_text_hand", return_value=hand_design) as hand, \
            mock.patch.dict(sys.modules, {
                "verilog_reader_slang": SimpleNamespace(
                    available=lambda: True,
                    parse_text=mock.Mock(return_value=slang_design),
                )
            }):
        result = vr.parse_text("default")
        slang = sys.modules["verilog_reader_slang"].parse_text
        if result is not hand_design or hand.call_count != 1 \
                or slang.call_count != 0:
            failures.append(
                ("default-not-hand-first", result, hand.call_count,
                 slang.call_count))

    # An explicit hand-parser rejection activates the bundled robustness
    # fallback.
    fallback_slang = mock.Mock(return_value=slang_design)
    with _without_parser_env(), \
            mock.patch.object(
                vr, "_parse_text_hand",
                side_effect=vr.VerilogError("unsupported syntax")), \
            mock.patch.dict(sys.modules, {
                "verilog_reader_slang": SimpleNamespace(
                    available=lambda: True,
                    parse_text=fallback_slang,
                )
            }):
        result = vr.parse_text("fallback")
        if result is not slang_design or fallback_slang.call_count != 1:
            failures.append(
                ("hand-rejection-no-slang-fallback", result,
                 fallback_slang.call_count))

    # Diagnostic opt-in tries pyslang before the hand parser.
    forced_slang = mock.Mock(return_value=slang_design)
    with _without_parser_env(), _env(CADA_USE_SLANG="1"), \
            mock.patch.object(
                vr, "_parse_text_hand", return_value=hand_design) as hand, \
            mock.patch.dict(sys.modules, {
                "verilog_reader_slang": SimpleNamespace(
                    available=lambda: True,
                    parse_text=forced_slang,
                )
            }):
        result = vr.parse_text("forced")
        if result is not slang_design or forced_slang.call_count != 1 \
                or hand.call_count != 0:
            failures.append(
                ("forced-slang-not-first", result, forced_slang.call_count,
                 hand.call_count))

    # A diagnostic pyslang failure still degrades safely to the hand parser.
    broken_slang = mock.Mock(side_effect=RuntimeError("slang failure"))
    with _without_parser_env(), _env(CADA_USE_SLANG="1"), \
            mock.patch.object(
                vr, "_parse_text_hand", return_value=hand_design) as hand, \
            mock.patch.dict(sys.modules, {
                "verilog_reader_slang": SimpleNamespace(
                    available=lambda: True,
                    parse_text=broken_slang,
                )
            }):
        result = vr.parse_text("forced fallback")
        if result is not hand_design or broken_slang.call_count != 1 \
                or hand.call_count != 1:
            failures.append(
                ("forced-slang-no-hand-fallback", result,
                 broken_slang.call_count, hand.call_count))

    # CADA_NO_SLANG is hand-only and takes precedence over CADA_USE_SLANG.
    disabled_slang = mock.Mock(return_value=slang_design)
    with _without_parser_env(), \
            _env(CADA_NO_SLANG="1", CADA_USE_SLANG="1"), \
            mock.patch.object(
                vr, "_parse_text_hand", return_value=hand_design) as hand, \
            mock.patch.dict(sys.modules, {
                "verilog_reader_slang": SimpleNamespace(
                    available=lambda: True,
                    parse_text=disabled_slang,
                )
            }):
        result = vr.parse_text("disabled")
        if result is not hand_design or disabled_slang.call_count != 0 \
                or hand.call_count != 1:
            failures.append(
                ("no-slang-precedence", result, disabled_slang.call_count,
                 hand.call_count))

    with _without_parser_env(), _env(CADA_NO_SLANG="1"), \
            mock.patch.object(
                vr, "_parse_text_hand",
                side_effect=vr.VerilogError("hand failure")), \
            mock.patch.dict(sys.modules, {
                "verilog_reader_slang": SimpleNamespace(
                    available=lambda: True,
                    parse_text=disabled_slang,
                )
            }):
        try:
            vr.parse_text("hand-only failure")
            failures.append(("hand-only-error-not-raised",))
        except vr.VerilogError:
            pass
    if disabled_slang.call_count != 0:
        failures.append(
            ("hand-only-invoked-slang", disabled_slang.call_count))

    if failures:
        print("PARSER POLICY FAILURES ({}):".format(len(failures)))
        for item in failures:
            print("  ", item)
        return 1
    print("parser policy: hand-first/fallback/force/disable PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())

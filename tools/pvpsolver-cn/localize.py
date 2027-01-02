#!/usr/bin/env python3
"""Automated Simplified Chinese localizer for PvP Solver (dajoey/lalalazy).

Pipeline:
1. Apply idempotent structural C# and .csproj patches (CJK line wrapping,
   Chinese sentence splitting, job display-name mapping, enum descriptions,
   and localized UI helpers).
2. Apply verified deterministic translations from translations.json across
   UI, settings catalog, decision tables, commands, and PvP rotation files,
   using a brace-aware C# string tokenizer with call-site safety guards.
3. Detect any newly added user-facing English strings at known safe UI sites
   and optionally auto-translate them via the DeepSeek API with the full
   FFXIV CN Lumina glossary, surrounding C# code context, and same-file
   examples. Validated translations are persisted back to translations.json.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any


# Directories scanned dynamically so upstream additions (new jobs, new tabs) are picked up.
DYNAMIC_SCAN_GLOBS = [
    "src/PvPSolver/PvPSolver/Basic/Attributes/**/*.cs",
    "src/PvPSolver/PvPSolver/Basic/Configuration/ConfigTypes.cs",
    "src/PvPSolver/PvPSolver/Basic/Configuration/Configs.cs",
    "src/PvPSolver/PvPSolver/Basic/Data/**/*.cs",
    "src/PvPSolver/PvPSolver/Basic/Decisions/**/*.cs",
    "src/PvPSolver/PvPSolver/Commands/**/*.cs",
    "src/PvPSolver/PvPSolver/Data/UiString.cs",
    "src/PvPSolver/PvPSolver/Extensions.cs",
    "src/PvPSolver/PvPSolver/Helpers/PvpSwitch.cs",
    "src/PvPSolver/PvPSolver/HubAdapter.cs",
    "src/PvPSolver/PvPSolver/RebornRotations/PVPRotations/**/*.cs",
    "src/PvPSolver/PvPSolver/RotationSolverPlugin.cs",
    "src/PvPSolver/PvPSolver/UI/**/*.cs",
    "src/Shared/LalaChangelog/**/*.cs",
    "src/Shared/LalaUiKit/**/*.cs",
]

JOB_CODES = {
    "PLD", "WAR", "DRK", "GNB", "WHM", "SCH", "AST", "SGE",
    "MNK", "DRG", "NIN", "SAM", "RPR", "VPR", "BRD", "MCH",
    "DNC", "BLM", "SMN", "RDM", "PCT", "GLA", "MRD", "PGL",
    "LNC", "ARC", "ROG", "CNJ", "THM", "ACN", "BLU",
    "TANK", "HEALER", "MELEE", "RANGED", "CASTER", "*",
}

# Intentional English UI strings that should never trigger AI auto-translation.
IGNORE_AI_STRINGS = {
    "PvP Solver",
    "PvPSolver",
    "GitHub",
    "Dalamud",
    "XIVLauncher",
    "Rotation Solver",
    "Alt",
    "Ctrl",
    "Shift",
    "X",
    "O",
    "?",
    "%",
    "...",
    "s",
    "ms",
    "HP",
    "MP",
    "DPS",
    "PvP",
    "PvE",
    "DTR",
    "Auto",
    "Manual",
    "Off",
    "Cleave",
    "Full",
    "TargetOnly",
    "Default PvP",
    "Default PVP",
    "Reborn",
    "UI",
    "ID",
}

# Short strings that should be stored under file_overrides instead of global strings when auto-learned.
SHORT_KEY_THRESHOLD = 14


@dataclass
class StringToken:
    start: int
    end: int
    raw: str
    value: str
    is_interp: bool
    is_verb: bool


def has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def parse_cs_string_literals(src: str) -> list[StringToken]:
    """Tokenize C# string literals, supporting escapes, verbatim @\"...\", and interpolated $\"...\" with nested {...}."""
    out: list[StringToken] = []
    i = 0
    n = len(src)
    while i < n:
        c = src[i]
        if c == "/" and i + 1 < n and src[i + 1] == "/":
            nl = src.find("\n", i)
            i = n if nl == -1 else nl + 1
            continue
        if c == "/" and i + 1 < n and src[i + 1] == "*":
            end = src.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        if c == "'":
            i += 1
            while i < n:
                if src[i] == "\\":
                    i += 2
                elif src[i] == "'":
                    i += 1
                    break
                else:
                    i += 1
            continue

        prefix_start = i
        is_interp = False
        is_verb = False
        j = i
        while j < n and src[j] in ("$", "@"):
            if src[j] == "$":
                is_interp = True
            if src[j] == "@":
                is_verb = True
            j += 1

        if j < n and src[j] == '"':
            # Skip C# raw string literals ("""...""")
            if src[j : j + 3] == '"""':
                qcount = 0
                while j + qcount < n and src[j + qcount] == '"':
                    qcount += 1
                close_idx = src.find('"' * qcount, j + qcount)
                i = n if close_idx == -1 else close_idx + qcount
                continue

            j += 1
            buf: list[str] = []
            brace_depth = 0
            while j < n:
                ch = src[j]
                if is_interp and brace_depth > 0:
                    if ch == "{":
                        brace_depth += 1
                        buf.append(ch)
                        j += 1
                    elif ch == "}":
                        brace_depth -= 1
                        buf.append(ch)
                        j += 1
                    elif ch == '"':
                        # Nested string literal inside an interpolation expression
                        buf.append(ch)
                        j += 1
                        while j < n:
                            if src[j] == "\\":
                                buf.append(src[j : j + 2])
                                j += 2
                            elif src[j] == '"':
                                buf.append('"')
                                j += 1
                                break
                            else:
                                buf.append(src[j])
                                j += 1
                    else:
                        buf.append(ch)
                        j += 1
                    continue

                if is_interp and ch == "{":
                    if j + 1 < n and src[j + 1] == "{":
                        buf.append("{{")
                        j += 2
                        continue
                    brace_depth += 1
                    buf.append(ch)
                    j += 1
                    continue

                if is_verb:
                    if ch == '"':
                        if j + 1 < n and src[j + 1] == '"':
                            buf.append('"')
                            j += 2
                        else:
                            j += 1
                            break
                    else:
                        buf.append(ch)
                        j += 1
                else:
                    if ch == "\\":
                        if j + 1 < n:
                            nxt = src[j + 1]
                            if nxt == "n":
                                buf.append("\n")
                                j += 2
                            elif nxt == "r":
                                buf.append("\r")
                                j += 2
                            elif nxt == "t":
                                buf.append("\t")
                                j += 2
                            elif nxt == '"':
                                buf.append('"')
                                j += 2
                            elif nxt == "\\":
                                buf.append("\\")
                                j += 2
                            elif nxt == "u" and j + 6 <= n:
                                buf.append(chr(int(src[j + 2 : j + 6], 16)))
                                j += 6
                            else:
                                buf.append(ch + nxt)
                                j += 2
                        else:
                            j += 1
                    elif ch == '"':
                        j += 1
                        break
                    else:
                        buf.append(ch)
                        j += 1

            out.append(StringToken(prefix_start, j, src[prefix_start:j], "".join(buf), is_interp, is_verb))
            i = j
            continue
        i += 1
    return out


def merge_concat(src: str, tokens: list[StringToken]) -> list[StringToken]:
    """Merge adjacent non-interpolated string literals joined by `+`."""
    merged: list[StringToken] = []
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        s, e, val, is_i, is_v = tok.start, tok.end, tok.value, tok.is_interp, tok.is_verb
        if not is_i:
            while idx + 1 < len(tokens):
                nxt = tokens[idx + 1]
                between = src[e : nxt.start]
                if not nxt.is_interp and re.fullmatch(r"\s*\+\s*", between):
                    e = nxt.end
                    val = val + nxt.value
                    idx += 1
                else:
                    break
        merged.append(StringToken(s, e, src[s:e], val, is_i, is_v))
        idx += 1
    return merged


def escape_cs_regular(value: str) -> str:
    """Format a regular C# string literal."""
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", "\\r")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def escape_cs_interpolated(value: str) -> str:
    """Format a C# interpolated string literal, preserving raw C# code inside `{...}`."""
    out: list[str] = []
    i = 0
    n = len(value)
    brace_depth = 0
    while i < n:
        ch = value[i]
        if brace_depth > 0:
            if ch == "{":
                brace_depth += 1
                out.append(ch)
                i += 1
            elif ch == "}":
                brace_depth -= 1
                out.append(ch)
                i += 1
            elif ch == '"':
                out.append(ch)
                i += 1
                while i < n:
                    if value[i] == "\\":
                        out.append(value[i : i + 2])
                        i += 2
                    elif value[i] == '"':
                        out.append('"')
                        i += 1
                        break
                    else:
                        out.append(value[i])
                        i += 1
            else:
                out.append(ch)
                i += 1
            continue

        if ch == "{":
            if i + 1 < n and value[i + 1] == "{":
                out.append("{{")
                i += 2
                continue
            brace_depth += 1
            out.append(ch)
            i += 1
        elif ch == "}":
            if i + 1 < n and value[i + 1] == "}":
                out.append("}}")
                i += 2
                continue
            out.append(ch)
            i += 1
        elif ch == "\\":
            out.append("\\\\")
            i += 1
        elif ch == '"':
            out.append('\\"')
            i += 1
        elif ch == "\r":
            out.append("\\r")
            i += 1
        elif ch == "\n":
            out.append("\\n")
            i += 1
        elif ch == "\t":
            out.append("\\t")
            i += 1
        else:
            out.append(ch)
            i += 1
    return '$"' + "".join(out) + '"'


def get_call_site_info(src: str, tok_start: int) -> tuple[str, int, str | None]:
    """Find the enclosing call/attribute name, 0-based argument index, and named arg/property if any."""
    # Check named argument (`Name = "..."` or `tip: "..."`) immediately preceding tok_start
    before_seg = src[max(0, tok_start - 80) : tok_start]
    named_param: str | None = None
    m_named = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\s*(?:=|:)\s*$", before_seg)
    if m_named:
        named_param = m_named.group(1)

    # Walk backwards to find the enclosing '('
    depth_paren = 0
    depth_bracket = 0
    depth_brace = 0
    arg_index = 0
    i = tok_start - 1
    in_str = False
    while i >= 0:
        ch = src[i]
        if ch == '"':
            # Count preceding backslashes to distinguish escaped quote
            bs = 0
            k = i - 1
            while k >= 0 and src[k] == "\\":
                bs += 1
                k -= 1
            if bs % 2 == 0:
                in_str = not in_str
            i -= 1
            continue
        if in_str:
            i -= 1
            continue

        if ch == ")":
            depth_paren += 1
        elif ch == "(":
            if depth_paren == 0 and depth_bracket == 0 and depth_brace == 0:
                # Extract identifier or `new Type` before '('
                head = src[max(0, i - 80) : i].rstrip()
                m_new = re.search(r"\bnew\s+([A-Za-z_][A-Za-z0-9_<>]*)$", head)
                if m_new:
                    return f"new {m_new.group(1)}", arg_index, named_param
                if re.search(r"\bnew$", head):
                    return "new", arg_index, named_param
                m_call = re.search(r"([A-Za-z_][A-Za-z0-9_.]*)$", head)
                if m_call:
                    return m_call.group(1), arg_index, named_param
                return "", arg_index, named_param
            if depth_paren > 0:
                depth_paren -= 1
        elif ch == "]":
            depth_bracket += 1
        elif ch == "[":
            if depth_bracket > 0:
                depth_bracket -= 1
            else:
                return "[array]", arg_index, named_param
        elif ch == "}":
            depth_brace += 1
        elif ch == "{":
            if depth_brace > 0:
                depth_brace -= 1
            else:
                return "{block}", arg_index, named_param
        elif ch == "," and depth_paren == 0 and depth_bracket == 0 and depth_brace == 0:
            arg_index += 1
        i -= 1

    return "", 0, named_param


def is_in_excluded_region(rel_path: str, src: str, pos: int) -> bool:
    """Skip developer-only debug regions and dead English branches inside RotationConfigWindow.cs."""
    if not rel_path.endswith("RotationConfigWindow.cs"):
        return False
    # Skip #region Debug (bottom of RotationConfigWindow.cs)
    dbg_idx = src.find("#region Debug")
    if dbg_idx != -1 and pos >= dbg_idx:
        return True
    # Skip DrawActionDebug() helper block
    act_dbg_start = src.find("static void DrawActionDebug()")
    if act_dbg_start != -1:
        act_dbg_end = src.find("#region List", act_dbg_start)
        if act_dbg_end != -1 and act_dbg_start <= pos < act_dbg_end:
            return True
    # Skip dead English `else` branch inside the reset confirmation modal
    modal_idx = src.find('ImGui.Text("确定要重置所有插件设置吗？")')
    if modal_idx != -1 and pos > modal_idx:
        else_idx = src.find("\t\t\telse\n", modal_idx)
        end_idx = src.find("ImGui.EndPopup();", modal_idx)
        if else_idx != -1 and end_idx != -1 and else_idx <= pos < end_idx:
            return True
    return False


def is_protected_token(rel_path: str, src: str, tok: StringToken) -> bool:
    """Return True if a token is an internal identifier/key/command and must NEVER be localized."""
    val = tok.value
    if not val or not val.strip():
        return True
    if is_in_excluded_region(rel_path, src, tok.start):
        return True
    if val.startswith("##"):
        return True
    if val.startswith(("http://", "https://", "mailto:")):
        return True
    if re.search(r"\.(json|exe|dll|png|svg|md|log|txt|xml)$", val, re.IGNORECASE):
        return True
    if val in JOB_CODES:
        return True

    # Inspect line context
    line_start = src.rfind("\n", 0, tok.start) + 1
    line_end = src.find("\n", tok.end)
    if line_end == -1:
        line_end = len(src)
    line = src[line_start:line_end]

    if re.search(r"\b(PluginLog|Serilog|Log)\.", line):
        return True
    if re.search(r"\bthrow\s+new\b", line):
        return True
    if re.match(r"^\s*(?:global\s+)?(?:using\s+[A-Za-z_]|namespace\b)", line):
        return True

    # Protect C# const string filter/section/window IDs in Configs.cs and WindowId declaration
    if rel_path.endswith("Configs.cs") and re.search(r"\bconst\s+string\b", line):
        return True
    if re.search(r"\bconst\s+string\s+WindowId\b", line):
        return True

    # Protect switch arm keys like `"Match" => PvpSettingsCatalog.Match`
    after_seg = src[tok.end : min(len(src), tok.end + 40)].lstrip()
    if after_seg.startswith("=>"):
        return True

    callee, arg_idx, named_param = get_call_site_info(src, tok.start)
    short_callee = callee.split(".")[-1]

    if named_param in ("LinkDescription", "GameVersion", "AssemblyVersion"):
        return True

    # Protect slash command literals except inside [UI(...)] or [Description(...)] labels
    if (val.startswith("/pvpsolver") or val.startswith("/pvs")) and short_callee not in ("UI", "Description"):
        return True

    # Protect 2nd element (internal tab key) in PvpAdvancedTab.Links tuples: ("Label", "Actions", "Help")
    if rel_path.endswith("PvpAdvancedTab.cs") and callee == "" and arg_idx == 1:
        return True

    # Protect ImGui / LalaUiKit widget IDs (arg 0)
    if callee.startswith(("PvpApprovedChrome.", "PopupChrome.")) and short_callee in (
        "Card", "Row", "Toggle", "Button", "InlineButton", "FlowButton", "Combo",
    ):
        if arg_idx == 0 and named_param is None:
            return True
    if callee.startswith("PvpUi.") and short_callee in ("PercentSlider", "SecondsSlider"):
        if arg_idx == 0 and named_param is None:
            return True
    if short_callee in ("InputTextWithHint", "IconButton") and arg_idx == 0:
        return True

    # Protect Rotation attribute metadata (internal rotation name, game version, links)
    if short_callee == "Rotation":
        return True

    # Protect [UI] Filter/Parent named args
    if short_callee == "UI" and named_param in ("Filter", "Parent", "PvPFilter"):
        return True

    # Protect [RotationConfig] non-Name args
    if short_callee == "RotationConfig" and named_param != "Name":
        return True

    # Protect PvpSettingsCatalog internal property/parent/defaultChoice/choice-name args
    if rel_path.endswith("PvpSettingsCatalog.cs"):
        if short_callee in ("Toggle", "Percent", "Seconds", "Choice"):
            if named_param == "parent":
                return True
            if arg_idx in (0, 2):  # tab var or property name
                return True
            if short_callee == "Choice" and arg_idx == 5:  # defaultChoice enum name
                return True
        if callee in ("new", "new SettingChoice") and arg_idx == 0:
            return True

    # Protect DefensiveTable internal actionName, job, defersTo
    if rel_path.endswith("DefensiveTable.cs"):
        if short_callee == "Fire" and arg_idx in (0, 2, 7):
            return True
        if callee in ("new", "new DefensiveRow") and arg_idx in (0, 2, 14):
            return True

    # Protect TargetingList internal enum name (arg 1)
    if rel_path.endswith("TargetingList.cs"):
        if callee in ("new", "new TargetingOption") and arg_idx == 1:
            return True

    # Protect dictionary/key lookup calls
    if short_callee in ("GetProperty", "ContainsKey", "TryGetValue", "OpenOn", "DrawTab"):
        return True

    return False


def strip_dynamic_segments(text: str, is_interp: bool) -> str:
    """Remove `{...}` interpolation expressions and `##...` ImGui IDs to inspect static human text."""
    s = re.sub(r"##.*$", "", text)
    if is_interp:
        for ph in extract_interp_placeholders(s):
            s = s.replace(ph, " ")
    return s


def is_safe_ai_site(rel_path: str, src: str, tok: StringToken) -> str | None:
    """Return a descriptive UI site tag if this token is a confirmed user-facing string safe for AI translation."""
    if rel_path.endswith("CanUseOption.cs"):
        return None
    if is_protected_token(rel_path, src, tok):
        return None
    val = tok.value.strip()
    if not val or has_cjk(val):
        return None
    if val in IGNORE_AI_STRINGS:
        return None
    # Inspect only the static text (outside `{...}` and `##...`) for English words
    static_text = strip_dynamic_segments(val, tok.is_interp)
    if not re.search(r"[A-Za-z]{3,}", static_text):
        return None

    callee, arg_idx, named_param = get_call_site_info(src, tok.start)
    short_callee = callee.split(".")[-1]

    if short_callee == "RotationConfig" and named_param == "Name":
        return "RotationConfig.Name"
    if short_callee == "UI" and (arg_idx == 0 or named_param == "Description"):
        return f"UI.{named_param or 'Label'}"
    if short_callee == "Description" and arg_idx == 0:
        return "Description"
    if rel_path.endswith("PvpSettingsCatalog.cs"):
        if short_callee in ("Toggle", "Percent", "Seconds", "Choice") and arg_idx in (1, 3, 4):
            role = {1: "section", 3: "label", 4: "help"}[arg_idx]
            return f"PvpSettingsCatalog.{short_callee}.{role}"
        if callee in ("new", "new SettingChoice") and arg_idx == 1:
            return "PvpSettingsCatalog.SettingChoice.label"
    if rel_path.endswith("DefensiveTable.cs"):
        if short_callee == "Fire" and arg_idx in (5, 6):
            return f"DefensiveTable.Fire.{'label' if arg_idx == 5 else 'what'}"
        if callee in ("new", "new DefensiveRow") and arg_idx in (12, 13):
            return f"DefensiveTable.DefensiveRow.{'label' if arg_idx == 12 else 'tooltip'}"
    if rel_path.endswith("TargetingList.cs"):
        if callee in ("new", "new TargetingOption") and arg_idx in (2, 3):
            return f"TargetingList.{'label' if arg_idx == 2 else 'help'}"
    if rel_path.endswith("FirstStartTutorialWindow.cs"):
        if callee in ("new", "new TutorialPage", "[array]"):
            return "FirstStartTutorialWindow.Step"
    if callee.startswith("PvpUi.") and short_callee in ("Heading", "Help", "Paragraph", "WarningText", "Tip", "Button") and arg_idx == 0:
        return f"PvpUi.{short_callee}"
    if callee.startswith("PvpApprovedChrome."):
        if short_callee in ("Row", "Toggle") and (arg_idx in (1, 2) or named_param in ("tip", "tag")):
            return f"PvpApprovedChrome.{short_callee}"
        if short_callee == "Notice" and arg_idx in (0, 1):
            return "PvpApprovedChrome.Notice"
        if short_callee == "Para" and arg_idx == 0:
            return "PvpApprovedChrome.Para"
        if short_callee in ("Button", "InlineButton", "FlowButton") and arg_idx == 1:
            return f"PvpApprovedChrome.{short_callee}"
    if callee.startswith("ImGui.") and short_callee in ("Text", "TextWrapped", "TextUnformatted", "Button", "TableHeader"):
        if arg_idx == 0:
            return f"ImGui.{short_callee}"
    if callee.startswith("ImGui.") and short_callee == "InputTextWithHint" and arg_idx == 1:
        return "ImGui.InputTextWithHint.hint"
    if short_callee == "HoveredTooltip" and arg_idx == 0:
        return "ImguiTooltips.HoveredTooltip"
    if callee.startswith("Widgets.") and short_callee in ("Title", "Secondary", "StateText") and arg_idx == 0:
        return f"Widgets.{short_callee}"
    if callee in ("Svc.Chat.Print", "Svc.Chat.PrintError", "Svc.Toasts.ShowNormal", "Svc.Toasts.ShowQuest", "Svc.Toasts.ShowError", "Notify.Success", "Notify.Error") and arg_idx == 0:
        return callee

    return None


# =============================================================================
# Stage 1: Idempotent Structural Patches
# =============================================================================

JOB_LABEL_METHOD = '''    /// <summary>Localized display name for a job or base class key.</summary>
    public static string LabelOf(string? key) => key switch
    {
        "PLD" => "骑士",
        "WAR" => "战士",
        "DRK" => "暗黑骑士",
        "GNB" => "绝枪战士",
        "WHM" => "白魔法师",
        "SCH" => "学者",
        "AST" => "占星术士",
        "SGE" => "贤者",
        "MNK" => "武僧",
        "DRG" => "龙骑士",
        "NIN" => "忍者",
        "SAM" => "武士",
        "RPR" => "钐镰客",
        "VPR" => "蝰蛇剑士",
        "BRD" => "吟游诗人",
        "MCH" => "机工士",
        "DNC" => "舞者",
        "BLM" => "黑魔法师",
        "SMN" => "召唤师",
        "RDM" => "赤魔法师",
        "PCT" => "绘灵法师",
        "GLA" => "剑术师",
        "MRD" => "斧术师",
        "PGL" => "格斗家",
        "LNC" => "枪术师",
        "ARC" => "弓箭手",
        "ROG" => "双剑师",
        "CNJ" => "幻术师",
        "THM" => "咒术师",
        "ACN" => "秘术师",
        "BLU" => "青魔法师",
        "CRP" => "刻木匠",
        "BSM" => "锻铁匠",
        "ARM" => "铸甲匠",
        "GSM" => "雕金匠",
        "LTW" => "制革匠",
        "WVR" => "裁衣匠",
        "ALC" => "炼金术士",
        "CUL" => "烹调师",
        "MIN" => "采矿工",
        "BTN" => "园艺工",
        "FSH" => "捕鱼人",
        _ => key ?? string.Empty,
    };'''

CJK_WRAP_CLASS = '''
/// <summary>Cached CJK-aware text wrapper that avoids Dear ImGui's ASCII-space-only word breaks.</summary>
internal static class CjkWrap
{
    private static readonly Dictionary<(string Text, int WidthPx, int FontPx), string> Cache = new();

    private static bool IsLineStartForbidden(char ch) =>
        ch is '，' or '。' or '、' or '：' or '；' or '！' or '？' or '）' or '》' or '】' or '」' or '』'
            or '”' or '’' or '·' or '…' or '—' or '％' or '～'
            or ',' or '.' or ':' or ';' or '!' or '?' or ')' or ']' or '}' or '%';

    private static bool IsLineEndForbidden(char ch) =>
        ch is '（' or '《' or '【' or '「' or '『' or '“' or '‘' or '(' or '[' or '{';

    private static bool IsAsciiWordChar(char ch) =>
        ch < 128 && ch != ' ' && ch != '\\t' && ch != '\\n' && ch != '\\r';

    private static T Measure<T>(float scale, Func<T> measure)
    {
        if (MathF.Abs(scale - 1f) < 0.001f)
            return measure();

        ImGui.SetWindowFontScale(scale);
        try
        {
            return measure();
        }
        finally
        {
            ImGui.SetWindowFontScale(1f);
        }
    }

    public static string Wrap(string text, float width, float scale = 1f)
    {
        if (string.IsNullOrEmpty(text) || width <= 1f)
            return text;

        float effWidth = MathF.Max(1f, width);
        int widthPx = Math.Max(1, (int)MathF.Floor(effWidth));
        int fontPx = Math.Max(1, (int)MathF.Round(ImGui.GetFontSize() * scale * 10f));
        var key = (text, widthPx, fontPx);
        if (Cache.TryGetValue(key, out string? cached))
            return cached;

        if (Cache.Count > 2048)
            Cache.Clear();

        string wrapped = Measure(scale, () => ComputeWrap(text, effWidth));
        Cache[key] = wrapped;
        return wrapped;
    }

    public static List<string> WrapLines(string text, float width, float scale, int maxLines, Func<string, float, float, string> fitText)
    {
        var lines = new List<string>();
        if (string.IsNullOrEmpty(text) || width <= 1f || maxLines <= 0)
            return lines;

        string wrapped = Wrap(text, width, scale);
        foreach (string line in wrapped.Split('\\n'))
            lines.Add(line);

        if (lines.Count > maxLines)
        {
            string rest = string.Join(string.Empty, lines.Skip(maxLines - 1));
            lines = lines.Take(maxLines - 1).ToList();
            lines.Add(fitText(rest, width, scale));
        }

        return lines;
    }

    public static void TextWrapped(string text, float? explicitWidth = null)
    {
        if (string.IsNullOrEmpty(text))
            return;

        float w = explicitWidth ?? ImGui.GetContentRegionAvail().X;
        if (w <= 40f)
        {
            ImGui.TextWrapped(text);
            return;
        }

        string wrapped = Wrap(text, MathF.Max(1f, w - 1f));
        ImGui.PushTextWrapPos(-1f);
        ImGui.TextUnformatted(wrapped);
        ImGui.PopTextWrapPos();
    }

    private static string ComputeWrap(string text, float maxWidth)
    {
        if (!text.Contains('\\n') && !text.Contains('\\r') && ImGui.CalcTextSize(text, false).X <= maxWidth)
            return text;

        var outLines = new List<string>();
        string normalized = text.Replace("\\r\\n", "\\n").Replace('\\r', '\\n');
        string[] paragraphs = normalized.Split('\\n');

        foreach (string para in paragraphs)
        {
            if (para.Length == 0)
            {
                outLines.Add(string.Empty);
                continue;
            }

            if (ImGui.CalcTextSize(para, false).X <= maxWidth)
            {
                outLines.Add(para);
                continue;
            }

            List<string> units = TokenizeUnits(para);
            string current = string.Empty;

            foreach (string unit in units)
            {
                if (unit == " ")
                {
                    if (current.Length == 0)
                        continue;

                    if (ImGui.CalcTextSize(current + " ", false).X <= maxWidth)
                    {
                        current += " ";
                    }
                    else
                    {
                        outLines.Add(current.TrimEnd());
                        current = string.Empty;
                    }
                    continue;
                }

                if (current.Length == 0)
                {
                    AppendUnitStartingLine(unit, maxWidth, outLines, ref current);
                    continue;
                }

                string candidate = current + unit;
                if (ImGui.CalcTextSize(candidate, false).X <= maxWidth)
                {
                    current = candidate;
                }
                else
                {
                    outLines.Add(current.TrimEnd());
                    current = string.Empty;
                    AppendUnitStartingLine(unit, maxWidth, outLines, ref current);
                }
            }

            outLines.Add(current.TrimEnd());
        }

        return string.Join("\\n", outLines);
    }

    private static void AppendUnitStartingLine(string unit, float maxWidth, List<string> outLines, ref string current)
    {
        if (ImGui.CalcTextSize(unit, false).X <= maxWidth || unit.Length <= 1)
        {
            current = unit;
            return;
        }

        // Oversized single token (e.g. long URL or slash command): break character by character.
        int i = 0;
        while (i < unit.Length)
        {
            int step = (char.IsHighSurrogate(unit[i]) && i + 1 < unit.Length) ? 2 : 1;
            string piece = unit.Substring(i, step);
            string candidate = current + piece;
            if (current.Length == 0 || ImGui.CalcTextSize(candidate, false).X <= maxWidth)
            {
                current = candidate;
            }
            else
            {
                outLines.Add(current);
                current = piece;
            }
            i += step;
        }
    }

    private static List<string> TokenizeUnits(string para)
    {
        var raw = new List<string>(para.Length);
        int i = 0;
        while (i < para.Length)
        {
            char ch = para[i];
            if (ch == ' ' || ch == '\\t')
            {
                raw.Add(" ");
                i++;
                continue;
            }

            if (IsAsciiWordChar(ch))
            {
                int start = i;
                i++;
                while (i < para.Length && IsAsciiWordChar(para[i]))
                    i++;
                raw.Add(para[start..i]);
                continue;
            }

            int step = (char.IsHighSurrogate(ch) && i + 1 < para.Length) ? 2 : 1;
            raw.Add(para.Substring(i, step));
            i += step;
        }

        // Apply kinsoku rules: attach opening punctuation to the next unit and closing punctuation to the previous unit.
        var units = new List<string>(raw.Count);
        string pendingPrefix = string.Empty;
        foreach (string tok in raw)
        {
            if (tok == " ")
            {
                if (pendingPrefix.Length > 0)
                {
                    units.Add(pendingPrefix);
                    pendingPrefix = string.Empty;
                }
                units.Add(tok);
                continue;
            }

            if (tok.Length == 1 && IsLineEndForbidden(tok[0]))
            {
                pendingPrefix += tok;
                continue;
            }

            if (pendingPrefix.Length == 0 && tok.Length == 1 && IsLineStartForbidden(tok[0])
                && units.Count > 0 && units[^1] != " ")
            {
                units[^1] += tok;
                continue;
            }

            units.Add(pendingPrefix + tok);
            pendingPrefix = string.Empty;
        }

        if (pendingPrefix.Length > 0)
            units.Add(pendingPrefix);

        return units;
    }
}
'''

CJK_WRAP_LINES = '''    /// <summary>Greedy CJK-aware wrap at the draw size, clamped to <paramref name="maxLines"/> with an ellipsis on the last line.</summary>
    internal static List<string> WrapLines(string text, float width, float scale, int maxLines)
        => CjkWrap.WrapLines(text, width, scale, maxLines, FitText);'''


def read_text_clean(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def write_text_preserve_eol(path: Path, text: str, prefer_crlf: bool) -> None:
    normalized = text.replace("\r\n", "\n")
    if prefer_crlf:
        normalized = normalized.replace("\n", "\r\n")
    path.write_text(normalized, encoding="utf-8", newline="")


def apply_patch(
    repo: Path,
    rel_path: str,
    name: str,
    fn,
    results: list[dict[str, str]],
    dry_run: bool,
) -> None:
    path = repo / rel_path
    if not path.exists():
        results.append({"patch": name, "file": rel_path, "status": "missing_file"})
        return
    raw = read_text_clean(path)
    prefer_crlf = "\r\n" in raw
    norm = raw.replace("\r\n", "\n")
    status, updated = fn(norm)
    results.append({"patch": name, "file": rel_path, "status": status})
    if status == "applied" and not dry_run:
        write_text_preserve_eol(path, updated, prefer_crlf)


def apply_structural_patches(repo: Path, dry_run: bool) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []

    # 1. PvPSolver.csproj metadata
    def p_csproj(s: str):
        if "仅限 PvP 的自动战斗循环（汉化版）" in s:
            return "already_applied", s
        s2, n1 = re.subn(
            r"<Punchline>.*?</Punchline>",
            "<Punchline>仅限 PvP 的自动战斗循环（汉化版）</Punchline>",
            s,
            count=1,
        )
        s2, n2 = re.subn(
            r"<Description>.*?</Description>",
            "<Description>FFXIV 的 PvP 专用自动战斗循环（简体中文汉化版），在 PvP 区域启用。</Description>",
            s2,
            count=1,
        )
        return ("applied", s2) if (n1 and n2) else ("miss", s)

    apply_patch(repo, "src/PvPSolver/PvPSolver/PvPSolver.csproj", "csproj_metadata", p_csproj, results, dry_run)

    # 2. ConfigTypes.AoEType [Description]
    def p_config_types(s: str):
        if '[Description("顺劈")]' in s:
            return "already_applied", s
        old = (
            "\t\t\t/// <summary>\n\t\t\t/// No AoE.\n\t\t\t/// </summary>\n\t\t\tOff = 0,\n\n"
            "\t\t\t/// <summary>\n\t\t\t/// Only single-target AoE.\n\t\t\t/// </summary>\n\t\t\tCleave = 1,\n\n"
            "\t\t\t/// <summary>\n\t\t\t/// Full AoE.\n\t\t\t/// </summary>\n\t\t\tFull = 2,"
        )
        new = (
            "\t\t\t/// <summary>\n\t\t\t/// No AoE.\n\t\t\t/// </summary>\n\t\t\t[Description(\"关闭\")]\n\t\t\tOff = 0,\n\n"
            "\t\t\t/// <summary>\n\t\t\t/// Only single-target AoE.\n\t\t\t/// </summary>\n\t\t\t[Description(\"顺劈\")]\n\t\t\tCleave = 1,\n\n"
            "\t\t\t/// <summary>\n\t\t\t/// Full AoE.\n\t\t\t/// </summary>\n\t\t\t[Description(\"全部\")]\n\t\t\tFull = 2,"
        )
        if old in s:
            return "applied", s.replace(old, new, 1)
        return "miss", s

    apply_patch(repo, "src/PvPSolver/PvPSolver/Basic/Configuration/ConfigTypes.cs", "config_types_aoe_desc", p_config_types, results, dry_run)

    # 3. RSCommandType.StateCommandTypeExtensions.CNString
    def p_rs_command_type(s: str):
        if 'StateCommandType.PvP => "PvP 开启",' in s:
            return "already_applied", s
        old = '\t\t\tStateCommandType.Auto => "自动目标",\n\t\t\tStateCommandType.Manual => "手动目标",'
        new = (
            '\t\t\tStateCommandType.Auto => "自动目标",\n'
            '\t\t\tStateCommandType.TargetOnly => "仅选目标",\n'
            '\t\t\tStateCommandType.Manual => "手动目标",\n'
            '\t\t\tStateCommandType.PvP => "PvP 开启",'
        )
        if old in s:
            return "applied", s.replace(old, new, 1)
        return "miss", s

    apply_patch(repo, "src/PvPSolver/PvPSolver/Basic/Data/RSCommandType.cs", "command_type_cnstring", p_rs_command_type, results, dry_run)

    # 4. DefensiveTable WorstCasePrefix + Fire suffix
    def p_defensive_table(s: str):
        if 'public const string WorstCasePrefix = "最坏情况：";' in s:
            return "already_applied", s
        changed = False
        if "    public const string WorstCase =" in s:
            s = s.replace(
                "    public const string WorstCase =",
                '    public const string WorstCasePrefix = "最坏情况：";\n\n    public const string WorstCase =',
                1,
            )
            changed = True
        if 'what + " Off by default. " + WorstCase' in s:
            s = s.replace('what + " Off by default. " + WorstCase', 'what + "默认关闭。" + WorstCase', 1)
            changed = True
        return ("applied", s) if changed else ("miss", s)

    apply_patch(repo, "src/PvPSolver/PvPSolver/Basic/Decisions/DefensiveTable.cs", "defensive_table_worst_case", p_defensive_table, results, dry_run)

    # 5. JobKey.LabelOf
    def p_job_key(s: str):
        if "public static string LabelOf(" in s:
            return "already_applied", s
        anchor = "    public static readonly IReadOnlyList<string> All = [.. Groups.SelectMany(g => g.Jobs)];"
        if anchor in s:
            return "applied", s.replace(anchor, anchor + "\n\n" + JOB_LABEL_METHOD, 1)
        return "miss", s

    apply_patch(repo, "src/PvPSolver/PvPSolver/Basic/Decisions/JobKey.cs", "job_key_label_of", p_job_key, results, dry_run)

    # 6. OptionText DefaultLabel + CJK Excerpt
    def p_option_text(s: str):
        if 'Regex.Split(text.Trim(), @"(?<=[.。])\\s*")' in s:
            return "already_applied", s
        old_def = (
            '        switch (kind)\n'
            '        {\n'
            '            case OptionKind.Bool:\n'
            '                return TryRead(defaultText, out bool on) ? (on ? "(default on)" : "(default off)") : "(default unknown)";\n'
            '            case OptionKind.Percent:\n'
            '                return TryRead(defaultText, out float ratio, culture)\n'
            '                    ? "(default " + ToPoints(ratio).ToString(CultureInfo.InvariantCulture) + "%)"\n'
            '                    : "(default unknown)";\n'
            '            case OptionKind.Float:\n'
            '            case OptionKind.Int:\n'
            '                return string.IsNullOrEmpty(defaultText) ? "(default unknown)" : "(default " + defaultText + ")";\n'
            '            default:\n'
            '                return string.IsNullOrEmpty(defaultText) ? "(default empty)" : "(default " + defaultText + ")";\n'
            '        }'
        )
        new_def = (
            '        switch (kind)\n'
            '        {\n'
            '            case OptionKind.Bool:\n'
            '                return TryRead(defaultText, out bool on) ? (on ? "（默认开启）" : "（默认关闭）") : "（默认未知）";\n'
            '            case OptionKind.Percent:\n'
            '                return TryRead(defaultText, out float ratio, culture)\n'
            '                    ? "（默认 " + ToPoints(ratio).ToString(CultureInfo.InvariantCulture) + "%）"\n'
            '                    : "（默认未知）";\n'
            '            case OptionKind.Float:\n'
            '            case OptionKind.Int:\n'
            '                return string.IsNullOrEmpty(defaultText) ? "（默认未知）" : "（默认 " + defaultText + "）";\n'
            '            default:\n'
            '                return string.IsNullOrEmpty(defaultText) ? "（默认为空）" : "（默认 " + defaultText + "）";\n'
            '        }'
        )
        old_exc = (
            '        string[] sentences = Regex.Split(text.Trim(), @"(?<=\\.)\\s+");\n'
            '        List<string> kept = [];\n'
            '        int length = 0;\n'
            '        foreach (string sentence in sentences)\n'
            '        {\n'
            '            if (stopAtPrefix.Length > 0 && sentence.StartsWith(stopAtPrefix, StringComparison.Ordinal))'
        )
        new_exc = (
            '        string[] sentences = Regex.Split(text.Trim(), @"(?<=[.。])\\s*");\n'
            '        List<string> kept = [];\n'
            '        int length = 0;\n'
            '        foreach (string rawSentence in sentences)\n'
            '        {\n'
            '            string sentence = rawSentence.Trim();\n'
            '            if (sentence.Length == 0)\n'
            '            {\n'
            '                continue;\n'
            '            }\n\n'
            '            if (stopAtPrefix.Length > 0 && sentence.StartsWith(stopAtPrefix, StringComparison.Ordinal))'
        )
        ok = False
        if old_def in s:
            s = s.replace(old_def, new_def, 1)
            ok = True
        if old_exc in s:
            s = s.replace(old_exc, new_exc, 1)
            s = s.replace("return string.Join(' ', kept);", "return string.Join(string.Empty, kept);", 1)
            ok = True
        return ("applied", s) if ok else ("miss", s)

    apply_patch(repo, "src/PvPSolver/PvPSolver/Basic/Decisions/OptionText.cs", "option_text_cjk", p_option_text, results, dry_run)

    # 7. PvpSettingsCatalog tab/section constants
    def p_catalog(s: str):
        if 'public const string DefensiveSection = "防御技能";' in s:
            return "already_applied", s
        old = (
            '    public const string Match = "Match", Survival = "Survival", Targeting = "Targeting", Display = "Display", Advanced = "Advanced";\n\n'
            '    private const string WindowsSection = "Windows (shown only in a PvP zone; settings can be changed anywhere)";'
        )
        new = (
            '    public const string Match = "对局", Survival = "生存", Targeting = "目标", MyJob = "我的职业", Display = "显示", Advanced = "高级";\n\n'
            '    public const string DefensiveSection = "防御技能";\n'
            '    public const string TeachingSection = "教学模式";\n'
            '    private const string WindowsSection = "悬浮窗口（仅在 PvP 区域显示；设置可在任意区域修改）";'
        )
        if old in s:
            return "applied", s.replace(old, new, 1)
        return "miss", s

    apply_patch(repo, "src/PvPSolver/PvPSolver/Basic/Decisions/PvpSettingsCatalog.cs", "catalog_constants", p_catalog, results, dry_run)

    # 8. RSCommands_StateSpecialCommand using + invalid UTF-8 dash
    def p_rs_state_cmd(s: str):
        if "using RotationSolver.Data;" in s and "\ufffd" not in s:
            return "already_applied", s
        changed = False
        if "using RotationSolver.Data;" not in s and "using RotationSolver.IPC;" in s:
            s = s.replace("using RotationSolver.IPC;", "using RotationSolver.Data;\nusing RotationSolver.IPC;", 1)
            changed = True
        if "\ufffd" in s:
            s = s.replace("\ufffd", "-")
            changed = True
        return ("applied", s) if changed else ("miss", s)

    apply_patch(repo, "src/PvPSolver/PvPSolver/Commands/RSCommands_StateSpecialCommand.cs", "commands_state_using", p_rs_state_cmd, results, dry_run)

    # 9. Extensions.cs CN ToStateString & ToSpecialString
    def p_extensions(s: str):
        if "SpecialCommandType.EndSpecial =>" in s:
            return "already_applied", s
        old = (
            '\t\tpublic static string ToStateString(this StateCommandType stateType, JobRole role)\n'
            '\t\t{\n'
            '\t\t\treturn stateType == StateCommandType.Auto || stateType == StateCommandType.TargetOnly\n'
            '\t\t\t\t? $"{stateType} ({DataCenter.TargetingType.GetDescription()})"\n'
            '\t\t\t\t: stateType.ToString();\n'
            '\t\t}\n\n'
            '\t\tpublic static string ToSpecialString(this SpecialCommandType specialType, JobRole role)\n'
            '\t\t{\n'
            '\t\t\treturn specialType.ToString();\n'
            '\t\t}'
        )
        new = (
            '\t\tpublic static string ToStateString(this StateCommandType stateType, JobRole role)\n'
            '\t\t{\n'
            '\t\t\treturn stateType == StateCommandType.Auto || stateType == StateCommandType.TargetOnly\n'
            '\t\t\t\t? $"{stateType.CNString()} ({DataCenter.TargetingType.GetDescription()})"\n'
            '\t\t\t\t: stateType.CNString();\n'
            '\t\t}\n\n'
            '\t\tpublic static string ToSpecialString(this SpecialCommandType specialType, JobRole role)\n'
            '\t\t{\n'
            '\t\t\treturn specialType switch\n'
            '\t\t\t{\n'
            '\t\t\t\tSpecialCommandType.EndSpecial => "结束特殊状态",\n'
            '\t\t\t\tSpecialCommandType.HealArea => "群体治疗",\n'
            '\t\t\t\tSpecialCommandType.HealSingle => "单体治疗",\n'
            '\t\t\t\tSpecialCommandType.DefenseArea => "群体防御",\n'
            '\t\t\t\tSpecialCommandType.DefenseSingle => "单体防御",\n'
            '\t\t\t\tSpecialCommandType.DispelStancePositional => "净化驱散",\n'
            '\t\t\t\tSpecialCommandType.MoveForward => "突进",\n'
            '\t\t\t\tSpecialCommandType.MoveBack => "后跳",\n'
            '\t\t\t\tSpecialCommandType.AntiKnockback => "防击退",\n'
            '\t\t\t\tSpecialCommandType.Burst => "爆发",\n'
            '\t\t\t\tSpecialCommandType.Speed => "加速",\n'
            '\t\t\t\tSpecialCommandType.LimitBreak => "极限技",\n'
            '\t\t\t\tSpecialCommandType.NoCasting => "禁止咏唱",\n'
            '\t\t\t\t_ => specialType.ToString(),\n'
            '\t\t\t};\n'
            '\t\t}'
        )
        if old in s:
            return "applied", s.replace(old, new, 1)
        return "miss", s

    apply_patch(repo, "src/PvPSolver/PvPSolver/Extensions.cs", "extensions_cn_state_special", p_extensions, results, dry_run)

    # 10. ControlWindow enum display methods
    def p_control_window(s: str):
        if "command.ToSpecialString(DataCenter.Role)" in s:
            return "already_applied", s
        changed = False
        pairs = [
            ('ImGui.Text(" Targeting: " + autoMode.ToString());', 'ImGui.Text(" 目标：" + autoMode.GetDescription());'),
            ('ImGuiHelper.SelectableButton("AoE: " + aoeType.ToString())', 'ImGuiHelper.SelectableButton("范围技：" + aoeType.GetDescription())'),
        ]
        for old, new in pairs:
            if old in s:
                s = s.replace(old, new, 1)
                changed = True
        # Distinguish SpecialCommandType overloads vs StateCommandType overload
        s2, n1 = re.subn(
            r"(SpecialCommandType command[\s\S]{0,400}?)string str = command\.ToString\(\);",
            r"\1string str = command.ToSpecialString(DataCenter.Role);",
            s,
            count=0,
        )
        s2, n2 = re.subn(
            r"(StateCommandType command[\s\S]{0,400}?)string str = command\.ToString\(\);",
            r"\1string str = command.CNString();",
            s2,
            count=1,
        )
        if n1 and n2:
            return "applied", s2
        return ("applied", s2) if changed else ("miss", s)

    apply_patch(repo, "src/PvPSolver/PvPSolver/UI/ControlWindow.cs", "control_window_cn_labels", p_control_window, results, dry_run)

    # 11. FirstStartTutorialWindow using + tab constants
    def p_tutorial_window(s: str):
        if "PvpSettingsCatalog.Match," in s:
            return "already_applied", s
        if "using RotationSolver.Decisions;" not in s and "using RotationSolver.UI.Pvp;" in s:
            s = s.replace("using RotationSolver.UI.Pvp;", "using RotationSolver.Decisions;\nusing RotationSolver.UI.Pvp;", 1)
        tab_map = {
            '"Match",': "PvpSettingsCatalog.Match,",
            '"Survival",': "PvpSettingsCatalog.Survival,",
            '"Targeting",': "PvpSettingsCatalog.Targeting,",
            '"My Job",': "PvpSettingsCatalog.MyJob,",
            '"Display",': "PvpSettingsCatalog.Display,",
            '"Advanced",': "PvpSettingsCatalog.Advanced,",
        }
        count = 0
        for en_lit, const_ref in tab_map.items():
            # Only replace when it is the 3rd arg right before the Bullets array `[`
            pattern = re.escape(en_lit) + r"(\s*\[)"
            s, n = re.subn(pattern, const_ref + r"\1", s)
            count += n
        return ("applied", s) if count > 0 else ("miss", s)

    apply_patch(repo, "src/PvPSolver/PvPSolver/UI/FirstStartTutorialWindow.cs", "tutorial_window_constants", p_tutorial_window, results, dry_run)

    # 12. ImGuiHelper NoItemsWarning
    def p_imgui_helper(s: str):
        if 'Widgets.StateText("没有可用项目！", UiState.Empty);' in s:
            return "already_applied", s
        old = 'Widgets.StateText("ConfigWindow_Condition_NoItemsWarning".Loc("There are no items!"), UiState.Empty);'
        if old in s:
            return "applied", s.replace(old, 'Widgets.StateText("没有可用项目！", UiState.Empty);', 1)
        return "miss", s

    apply_patch(repo, "src/PvPSolver/PvPSolver/UI/ImGuiHelper.cs", "imgui_helper_no_items", p_imgui_helper, results, dry_run)

    # 13. PvpApprovedChrome CJK-aware wrapping (WrappedHeight, WrapLines, Text, Tip)
    def p_chrome_wrap(s: str):
        if "CjkWrap.WrapLines(" in s and "CjkWrap.Wrap(text, wrapWidth, scale)" in s:
            return "already_applied", s
        s2 = s
        s2 = s2.replace(
            "internal static float WrappedHeight(string text, float width, float scale = 1f)\n"
            "        => text.Length == 0 ? 0 : Measure(scale, () => ImGui.CalcTextSize(text, false, MathF.Max(1, width)).Y);",
            "internal static float WrappedHeight(string text, float width, float scale = 1f)\n"
            "        => text.Length == 0 ? 0 : Measure(scale, () => ImGui.CalcTextSize(CjkWrap.Wrap(text, MathF.Max(1, width), 1f), false, 0f).Y);",
            1,
        )
        pattern = r"    /// <summary>Greedy word wrap.*?\n    internal static List<string> WrapLines\(string text, float width, float scale, int maxLines\)\n    \{[\s\S]*?\n        return lines;\n    \}"
        s2, _ = re.subn(pattern, lambda _: CJK_WRAP_LINES, s2, count=1)
        s2 = s2.replace(
            "draw.AddText(ImGui.GetFont(), ImGui.GetFontSize() * scale, pos, Theme.Pack(color), text, wrapWidth);",
            "string drawn = wrapWidth > 0f ? CjkWrap.Wrap(text, wrapWidth, scale) : text;\n        draw.AddText(ImGui.GetFont(), ImGui.GetFontSize() * scale, pos, Theme.Pack(color), drawn, 0f);",
            1,
        )
        s2 = s2.replace(
            "        using var wrapPos = ImRaii.TextWrapPos(wrap);\n        ImGui.TextUnformatted(text);",
            "        ImGui.PushTextWrapPos(-1f);\n        ImGui.TextUnformatted(CjkWrap.Wrap(text, wrap));\n        ImGui.PopTextWrapPos();",
            1,
        )
        return ("applied", s2) if s2 != s else ("miss", s)

    apply_patch(repo, "src/PvPSolver/PvPSolver/UI/Pvp/PvpApprovedChrome.cs", "chrome_cjk_wrap", p_chrome_wrap, results, dry_run)

    # 14. PvpApprovedShell MyJob constant
    def p_shell_myjob(s: str):
        if 'if (page == PvpSettingsCatalog.MyJob)' in s:
            return "already_applied", s
        s2 = s.replace('new("My Job",', 'new(PvpSettingsCatalog.MyJob,', 1)
        s2 = s2.replace('if (page == "My Job")', 'if (page == PvpSettingsCatalog.MyJob)', 1)
        return ("applied", s2) if s2 != s else ("miss", s)

    apply_patch(repo, "src/PvPSolver/PvPSolver/UI/Pvp/PvpApprovedShell.cs", "shell_my_job_const", p_shell_myjob, results, dry_run)

    # 15. PvpDisplayTab TeachingSection constant
    def p_display_tab(s: str):
        if "section == PvpSettingsCatalog.TeachingSection" in s:
            return "already_applied", s
        old = 'section == "Teaching mode"'
        if old in s:
            return "applied", s.replace(old, "section == PvpSettingsCatalog.TeachingSection", 1)
        return "miss", s

    apply_patch(repo, "src/PvPSolver/PvPSolver/UI/Pvp/PvpDisplayTab.cs", "display_tab_teaching_section", p_display_tab, results, dry_run)

    # 16. PvpJobTab picker chip label, WorstCasePrefix, PercentSlider text
    def p_job_tab(s: str):
        if "DefensiveTable.WorstCasePrefix" in s:
            return "already_applied", s
        s2 = s
        s2 = s2.replace(
            'float w = MathF.Max(56, PvpApprovedChrome.TextWidth(job) + 24);',
            'string label = JobKey.LabelOf(job);\n                float w = MathF.Max(56, PvpApprovedChrome.TextWidth(label) + 24);',
            1,
        )
        s2 = s2.replace(
            'PvpApprovedChrome.Button("job_" + group.Name + "_" + job, job,',
            'PvpApprovedChrome.Button("job_" + group.Name + "_" + job, label,',
            1,
        )
        s2 = s2.replace(
            'OptionText.Excerpt(row.Tooltip, 300, "Worst case:")',
            'OptionText.Excerpt(row.Tooltip, 300, DefensiveTable.WorstCasePrefix)',
            1,
        )
        s2 = s2.replace(
            '"Use when HP is " + OperatorOf(row)',
            '"体力" + OperatorOf(row) + "此百分比时使用"',
            1,
        )
        return ("applied", s2) if s2 != s else ("miss", s)

    apply_patch(repo, "src/PvPSolver/PvPSolver/UI/Pvp/PvpJobTab.cs", "job_tab_cn_labels", p_job_tab, results, dry_run)

    # 17. PvpSettingsWindow MyJob constant & OpenOn EN->CN fallback
    def p_settings_window(s: str):
        if '"Match" => PvpSettingsCatalog.Match,' in s:
            return "already_applied", s
        s2 = s.replace('("My Job", PvpJobTab.Draw),', "(PvpSettingsCatalog.MyJob, PvpJobTab.Draw),", 1)
        old_open = "    internal static void OpenOn(string page)\n    {\n        PvpSettingsWindow? window = _current;"
        new_open = (
            "    internal static void OpenOn(string page)\n"
            "    {\n"
            "        page = page switch\n"
            "        {\n"
            '            "Match" => PvpSettingsCatalog.Match,\n'
            '            "Survival" => PvpSettingsCatalog.Survival,\n'
            '            "Targeting" => PvpSettingsCatalog.Targeting,\n'
            '            "My Job" => PvpSettingsCatalog.MyJob,\n'
            '            "Display" => PvpSettingsCatalog.Display,\n'
            '            "Advanced" => PvpSettingsCatalog.Advanced,\n'
            "            _ => page,\n"
            "        };\n"
            "        PvpSettingsWindow? window = _current;"
        )
        if old_open in s2:
            s2 = s2.replace(old_open, new_open, 1)
            return "applied", s2
        return "miss", s

    apply_patch(repo, "src/PvPSolver/PvPSolver/UI/Pvp/PvpSettingsWindow.cs", "settings_window_open_on", p_settings_window, results, dry_run)

    # 18. PvpSurvivalTab DefensiveSection constant
    def p_survival_tab(s: str):
        if "section == PvpSettingsCatalog.DefensiveSection" in s:
            return "already_applied", s
        old = 'section == "Defensive abilities"'
        if old in s:
            return "applied", s.replace(old, "section == PvpSettingsCatalog.DefensiveSection", 1)
        return "miss", s

    apply_patch(repo, "src/PvPSolver/PvPSolver/UI/Pvp/PvpSurvivalTab.cs", "survival_tab_defensive_section", p_survival_tab, results, dry_run)

    # 19. PvpTargetingTab Chinese separator
    def p_targeting_tab(s: str):
        if 'string.Join("、", TargetingList.Default.Select(TargetingList.LabelOf)) + "。"' in s:
            return "already_applied", s
        old = 'string.Join(", ", TargetingList.Default.Select(TargetingList.LabelOf)) + "."'
        if old in s:
            return "applied", s.replace(old, 'string.Join("、", TargetingList.Default.Select(TargetingList.LabelOf)) + "。"', 1)
        return "miss", s

    apply_patch(repo, "src/PvPSolver/PvPSolver/UI/Pvp/PvpTargetingTab.cs", "targeting_tab_join_cn", p_targeting_tab, results, dry_run)

    # 20. PvpTutorialView Open the X tab
    def p_tutorial_view(s: str):
        if '$"打开“{page.Tab}”标签页"' in s:
            return "already_applied", s
        old = '"Open the " + page.Tab + " tab"'
        if old in s:
            return "applied", s.replace(old, '$"打开“{page.Tab}”标签页"', 1)
        return "miss", s

    apply_patch(repo, "src/PvPSolver/PvPSolver/UI/Pvp/PvpTutorialView.cs", "tutorial_view_open_tab", p_tutorial_view, results, dry_run)

    # 21. RotationConfigWindow CNLanguageClient, OpenFirstStartTutorial, DNC/SGE job names
    def p_config_window(s: str):
        if "public bool CNLanguageClient => true;" in s:
            return "already_applied", s
        s2 = s
        s2 = s2.replace(
            'public bool CNLanguageClient => _cachedDiagInfo?.Language.ToString() == "Chinese";',
            "public bool CNLanguageClient => true;",
            1,
        )
        old_tut = '\t\tif (ImGui.Button("Open First Start Tutorial"))\n\t\t{\n\t\t\tService.Config.TutorialDone = false;\n\t\t}'
        new_tut = '\t\tif (ImGui.Button("打开新手引导教程"))\n\t\t{\n\t\t\tService.Config.TutorialDone = false;\n\t\t\tPvPSolverPlugin.OpenFirstStartTutorial();\n\t\t}'
        s2 = s2.replace(old_tut, new_tut, 1)
        s2 = s2.replace(
            "string jobName = job.ToString();",
            "string jobName = RotationSolver.Decisions.JobKey.LabelOf(job.ToString());",
        )
        return ("applied", s2) if s2 != s else ("miss", s)

    apply_patch(repo, "src/PvPSolver/PvPSolver/UI/RotationConfigWindow.cs", "config_window_cn_helpers", p_config_window, results, dry_run)

    # 22. RotationConfigWindowTab CompatibleType descriptions
    def p_compat_type(s: str):
        if '[Description("技能释放冲突")]' in s:
            return "already_applied", s
        old = (
            "public enum CompatibleType : byte\n"
            "{\n"
            "\tSkill_Usage = 1 << 0,\n"
            "\tSkill_Selection = 1 << 1,\n"
            "\tCrash = 1 << 2,\n"
            "\tBroken = 1 << 3,\n"
            "}"
        )
        new = (
            "public enum CompatibleType : byte\n"
            "{\n"
            '\t[Description("技能释放冲突")]\n'
            "\tSkill_Usage = 1 << 0,\n"
            '\t[Description("技能决策冲突")]\n'
            "\tSkill_Selection = 1 << 1,\n"
            '\t[Description("导致崩溃")]\n'
            "\tCrash = 1 << 2,\n"
            '\t[Description("功能失效")]\n'
            "\tBroken = 1 << 3,\n"
            "}"
        )
        if old in s:
            return "applied", s.replace(old, new, 1)
        return "miss", s

    apply_patch(repo, "src/PvPSolver/PvPSolver/UI/RotationConfigWindowTab.cs", "compat_type_desc", p_compat_type, results, dry_run)

    # 23. RotationConfigWindow_Config TargetingType combo names
    def p_config_targeting_combo(s: str):
        if "Enum.GetValues<TargetingType>().Select(t => t.GetDescription()).ToArray()" in s:
            return "already_applied", s
        old = "string[] names = Enum.GetNames<TargetingType>();"
        if old in s:
            return "applied", s.replace(old, "string[] names = Enum.GetValues<TargetingType>().Select(t => t.GetDescription()).ToArray();", 1)
        return "miss", s

    apply_patch(repo, "src/PvPSolver/PvPSolver/UI/RotationConfigWindow_Config.cs", "config_targeting_combo", p_config_targeting_combo, results, dry_run)

    # 24. LalaChangelog ChangelogWindow SectionLabel & version count
    def p_changelog(s: str):
        if "private static string SectionLabel(" in s:
            return "already_applied", s
        s2 = s
        s2 = s2.replace(
            "PopupChrome.Text(draw, new Vector2(origin.X + Pad + 14, origin.Y + y), section.Name, color);",
            "PopupChrome.Text(draw, new Vector2(origin.X + Pad + 14, origin.Y + y), SectionLabel(section), color);",
            1,
        )
        s2 = s2.replace(
            'var detail = count == 0 ? "No release notes" : count == 1 ? "1 version" : $"{count} versions";',
            'var detail = count == 0 ? "无更新日志" : $"共 {count} 个版本";',
            1,
        )
        anchor = "    private static Vector4 ColorFor(ChangelogSectionKind kind) => kind switch"
        helper = (
            "    private static string SectionLabel(ChangelogSection section) => section.Kind switch\n"
            "    {\n"
            '        ChangelogSectionKind.Added => "新增",\n'
            '        ChangelogSectionKind.Changed => "变更",\n'
            '        ChangelogSectionKind.Fixed => "修复",\n'
            '        ChangelogSectionKind.Removed => "移除",\n'
            '        ChangelogSectionKind.Notes => "说明",\n'
            "        _ => section.Name,\n"
            "    };\n\n"
        )
        if anchor in s2:
            s2 = s2.replace(anchor, helper + anchor, 1)
            return "applied", s2
        return "miss", s

    apply_patch(repo, "src/Shared/LalaChangelog/ChangelogWindow.cs", "changelog_section_label", p_changelog, results, dry_run)

    # 25. UiString ConfigWindow_Rotation_Configuration disambiguation ("Configuration" appears twice)
    def p_uistring_rot_cfg(s: str):
        if '[Description("循环配置")]\n\t\tConfigWindow_Rotation_Configuration,' in s:
            return "already_applied", s
        old = '[Description("Configuration")]\n\t\tConfigWindow_Rotation_Configuration,'
        new = '[Description("循环配置")]\n\t\tConfigWindow_Rotation_Configuration,'
        if old in s:
            return "applied", s.replace(old, new, 1)
        return "miss", s

    apply_patch(repo, "src/PvPSolver/PvPSolver/Data/UiString.cs", "uistring_rotation_cfg", p_uistring_rot_cfg, results, dry_run)

    # 26. LalaUiKit PopupChrome + shared CjkWrap helper
    def p_popup_chrome_cjk(s: str):
        if "internal static class CjkWrap" in s:
            return "already_applied", s
        s2 = s
        if "using System.Collections.Generic;" not in s2:
            s2 = s2.replace("using System;", "using System;\nusing System.Collections.Generic;", 1)
        s2 = s2.replace(
            "public static float WrappedHeight(string text, float width, float scale = 1f)\n"
            "        => text.Length == 0 ? 0 : Measure(scale, () => ImGui.CalcTextSize(text, false, MathF.Max(1, width)).Y);",
            "public static float WrappedHeight(string text, float width, float scale = 1f)\n"
            "        => text.Length == 0 ? 0 : Measure(scale, () => ImGui.CalcTextSize(CjkWrap.Wrap(text, MathF.Max(1, width), 1f), false, 0f).Y);",
            1,
        )
        s2 = s2.replace(
            "draw.AddText(ImGui.GetFont(), ImGui.GetFontSize() * scale, pos, Theme.Pack(color), text, wrapWidth);",
            "var drawn = wrapWidth > 0f ? CjkWrap.Wrap(text, wrapWidth, scale) : text;\n        draw.AddText(ImGui.GetFont(), ImGui.GetFontSize() * scale, pos, Theme.Pack(color), drawn, 0f);",
            1,
        )
        s2 = s2.replace(
            "        ImGui.PushTextWrapPos(wrap);\n        ImGui.TextUnformatted(text);\n        ImGui.PopTextWrapPos();",
            "        ImGui.PushTextWrapPos(-1f);\n        ImGui.TextUnformatted(CjkWrap.Wrap(text, wrap));\n        ImGui.PopTextWrapPos();",
            1,
        )
        s2 = s2.rstrip() + "\n" + CJK_WRAP_CLASS
        return ("applied", s2) if s2 != s else ("miss", s)

    apply_patch(repo, "src/Shared/LalaUiKit/PopupChrome.cs", "popup_chrome_cjk_wrap", p_popup_chrome_cjk, results, dry_run)

    # 27. PvpUi.Tip CJK wrapping
    def p_pvp_ui_tip(s: str):
        if "CjkWrap.Wrap(text, ImGui.GetFontSize() * 28f)" in s:
            return "already_applied", s
        old = (
            "            using var wrap = ImRaii.TextWrapPos(ImGui.GetFontSize() * 28f);\n"
            "            ImGui.TextUnformatted(text);"
        )
        new = (
            "            ImGui.PushTextWrapPos(-1f);\n"
            "            ImGui.TextUnformatted(CjkWrap.Wrap(text, ImGui.GetFontSize() * 28f));\n"
            "            ImGui.PopTextWrapPos();"
        )
        if old in s:
            return "applied", s.replace(old, new, 1)
        return "miss", s

    apply_patch(repo, "src/PvPSolver/PvPSolver/UI/Pvp/PvpUi.cs", "pvp_ui_cjk_tip", p_pvp_ui_tip, results, dry_run)

    # 28. ImguiTooltips CJK wrapping
    def p_imgui_tooltips(s: str):
        if "CjkWrap.Wrap(text," in s:
            return "already_applied", s
        s2 = s.replace(
            "ShowTooltip(() => ImGui.Text(text));",
            "ShowTooltip(() =>\n\t\t\t{\n\t\t\t\tImGui.PushTextWrapPos(-1f);\n\t\t\t\tImGui.TextUnformatted(CjkWrap.Wrap(text, MathF.Max(320f, ImGui.GetFontSize() * 28f)));\n\t\t\t\tImGui.PopTextWrapPos();\n\t\t\t});",
        )
        return ("applied", s2) if s2 != s else ("miss", s)

    apply_patch(repo, "src/PvPSolver/PvPSolver/UI/ImguiTooltips.cs", "imgui_tooltips_cjk_wrap", p_imgui_tooltips, results, dry_run)

    # 29. LalaUiKit Widgets CJK wrapping (SecondaryWrapped & InfoBox)
    def p_widgets_cjk(s: str):
        if "CjkWrap.TextWrapped(text);" in s:
            return "already_applied", s
        s2 = s.replace(
            "        ImGui.TextWrapped(text);",
            "        CjkWrap.TextWrapped(text);",
            1,
        )
        old_info = (
            "        var textH = ImGui.CalcTextSize(text, false, w - (pad * 2) - Theme.Unit).Y;\n"
            "        var h = (pad * 2) + MathF.Max(textH, lineH);\n"
            "        ImGui.GetWindowDrawList().AddRectFilled(p, p + new Vector2(w, h), Theme.Pack(Theme.Surface), 4f);\n"
            "        ImGui.GetWindowDrawList().AddRectFilled(p, p + new Vector2(2f, h), Theme.Pack(Copy.MarkColor(tone)));\n"
            "        ImGui.GetWindowDrawList().AddRect(p, p + new Vector2(w, h), Theme.Pack(Theme.SurfaceBorder), 4f);\n"
            "        ImGui.SetCursorPos(ImGui.GetCursorPos() + new Vector2(pad, pad));\n"
            "        ImGui.PushTextWrapPos(ImGui.GetCursorPosX() + w - (pad * 2));\n"
            "        SecondaryWrapped(text);\n"
            "        ImGui.PopTextWrapPos();"
        )
        new_info = (
            "        var wrapW = MathF.Max(1f, w - (pad * 2) - Theme.Unit);\n"
            "        var wrapped = CjkWrap.Wrap(text, wrapW);\n"
            "        var textH = ImGui.CalcTextSize(wrapped, false, 0f).Y;\n"
            "        var h = (pad * 2) + MathF.Max(textH, lineH);\n"
            "        ImGui.GetWindowDrawList().AddRectFilled(p, p + new Vector2(w, h), Theme.Pack(Theme.Surface), 4f);\n"
            "        ImGui.GetWindowDrawList().AddRectFilled(p, p + new Vector2(2f, h), Theme.Pack(Copy.MarkColor(tone)));\n"
            "        ImGui.GetWindowDrawList().AddRect(p, p + new Vector2(w, h), Theme.Pack(Theme.SurfaceBorder), 4f);\n"
            "        ImGui.SetCursorPos(ImGui.GetCursorPos() + new Vector2(pad, pad));\n"
            "        ImGui.PushStyleColor(ImGuiCol.Text, Theme.TextSecondary);\n"
            "        ImGui.PushTextWrapPos(-1f);\n"
            "        ImGui.TextUnformatted(wrapped);\n"
            "        ImGui.PopTextWrapPos();\n"
            "        ImGui.PopStyleColor();"
        )
        s2 = s2.replace(old_info, new_info, 1)
        return ("applied", s2) if s2 != s else ("miss", s)

    apply_patch(repo, "src/Shared/LalaUiKit/Widgets.cs", "widgets_cjk_wrap", p_widgets_cjk, results, dry_run)

    # 30. Legacy ImGui.TextWrapped call sites -> LalaUiKit.CjkWrap.TextWrapped
    legacy_wrap_files = [
        "src/PvPSolver/PvPSolver/UI/RotationConfigWindow.cs",
        "src/PvPSolver/PvPSolver/UI/RotationConfigWindow_Config.cs",
        "src/PvPSolver/PvPSolver/UI/ImGuiHelper.cs",
    ]
    searchable_dir = repo / "src/PvPSolver/PvPSolver/UI/SearchableConfigs"
    if searchable_dir.is_dir():
        for p in sorted(searchable_dir.glob("*.cs")):
            legacy_wrap_files.append(p.relative_to(repo).as_posix())

    def p_legacy_text_wrapped(s: str):
        if "LalaUiKit.CjkWrap.TextWrapped(" in s and "ImGui.TextWrapped(" not in s:
            return "already_applied", s
        s2 = s.replace(
            "ImGui.PushTextWrapPos(ImGui.GetCursorPosX() + wrapWidth);\n\t\t\t\t\tImGui.TextWrapped(tooltip);\n\t\t\t\t\tImGui.PopTextWrapPos();",
            "LalaUiKit.CjkWrap.TextWrapped(tooltip, wrapWidth);",
        )
        s2 = s2.replace("ImGui.TextWrapped(", "LalaUiKit.CjkWrap.TextWrapped(")
        return ("applied", s2) if s2 != s else ("already_applied", s)

    for lwf in legacy_wrap_files:
        patch_id = "cjk_text_wrapped_" + Path(lwf).stem.lower()
        apply_patch(repo, lwf, patch_id, p_legacy_text_wrapped, results, dry_run)

    return results


# =============================================================================
# Stage 2: Deterministic String Localization
# =============================================================================

def collect_target_files(repo: Path, translations: dict[str, Any]) -> list[str]:
    paths: set[str] = set()
    for pattern in DYNAMIC_SCAN_GLOBS:
        for p in repo.glob(pattern):
            if p.is_file() and p.suffix == ".cs":
                paths.add(p.relative_to(repo).as_posix())
    # Also include any explicitly referenced file in translations.json
    for rel in list(translations.get("file_overrides", {}).keys()) + list(translations.get("interpolated", {}).keys()):
        if (repo / rel).is_file():
            paths.add(rel)
    return sorted(paths)


def apply_dictionary_to_file(
    repo: Path,
    rel_path: str,
    translations: dict[str, Any],
    dry_run: bool,
) -> tuple[int, list[dict[str, Any]]]:
    """Apply dictionary replacements to one C# file and collect any remaining safe AI candidates."""
    path = repo / rel_path
    raw = read_text_clean(path)
    prefer_crlf = "\r\n" in raw
    src = raw.replace("\r\n", "\n")

    global_map: dict[str, str] = translations.get("strings", {})
    file_map: dict[str, str] = translations.get("file_overrides", {}).get(rel_path, {})
    interp_map: dict[str, str] = translations.get("interpolated", {}).get(rel_path, {})

    tokens = merge_concat(src, parse_cs_string_literals(src))
    replacements: list[tuple[int, int, str]] = []
    untranslated: list[dict[str, Any]] = []

    lines = src.splitlines()
    for tok in tokens:
        if is_protected_token(rel_path, src, tok):
            continue

        translated: str | None = None
        if tok.is_interp:
            if tok.value in interp_map:
                translated = interp_map[tok.value]
        else:
            if tok.value in file_map:
                translated = file_map[tok.value]
            elif tok.value in global_map:
                translated = global_map[tok.value]

        if translated is not None:
            formatted = escape_cs_interpolated(translated) if tok.is_interp else escape_cs_regular(translated)
            if formatted != tok.raw:
                replacements.append((tok.start, tok.end, formatted))
            continue

        # Not in dictionary — check if this is a confirmed user-facing English UI string
        site = is_safe_ai_site(rel_path, src, tok)
        if site is not None:
            line_no = src.count("\n", 0, tok.start) + 1
            ctx_start = max(0, line_no - 4)
            ctx_end = min(len(lines), line_no + 3)
            code_context = "\n".join(f"{ln + 1}: {lines[ln]}" for ln in range(ctx_start, ctx_end))
            untranslated.append({
                "file": rel_path,
                "line": line_no,
                "site": site,
                "source": tok.value,
                "is_interpolated": tok.is_interp,
                "code_context": code_context,
            })

    if replacements and not dry_run:
        # Apply from back to front so character offsets stay valid
        buf = src
        for s, e, rep in reversed(replacements):
            buf = buf[:s] + rep + buf[e:]
        write_text_preserve_eol(path, buf, prefer_crlf)

    return len(replacements), untranslated


# =============================================================================
# Stage 3: Context-Rich DeepSeek Auto-Translation Fallback
# =============================================================================

def extract_interp_placeholders(text: str) -> list[str]:
    """Extract `{...}` interpolation expressions (ignoring escaped `{{`)."""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] == "{":
            if i + 1 < n and text[i + 1] == "{":
                i += 2
                continue
            start = i
            depth = 1
            i += 1
            while i < n and depth > 0:
                if text[i] == "{":
                    depth += 1
                elif text[i] == "}":
                    depth -= 1
                elif text[i] == '"':
                    i += 1
                    while i < n:
                        if text[i] == "\\":
                            i += 2
                        elif text[i] == '"':
                            i += 1
                            break
                        else:
                            i += 1
                    continue
                i += 1
            out.append(text[start:i])
        else:
            i += 1
    return out


def validate_ai_translation(source: str, translated: str, is_interp: bool) -> tuple[bool, str]:
    """Validate an AI translation so broken placeholders or commands can never break the C# build."""
    if not isinstance(translated, str) or not translated.strip():
        return False, "empty"
    if "```" in translated:
        return False, "contains_code_fence"
    if not has_cjk(translated):
        return False, "no_cjk"

    # Verify slash commands are preserved
    for cmd in re.findall(r"/(?:pvpsolver|pvs|xllog|statusoff)\b", source):
        if cmd not in translated:
            return False, f"missing_command:{cmd}"

    # Verify C# interpolation placeholders or format placeholders `{0}`, `{0:N0}`
    if is_interp:
        src_ph = sorted(extract_interp_placeholders(source))
        dst_ph = sorted(extract_interp_placeholders(translated))
        if src_ph != dst_ph:
            return False, f"interp_placeholder_mismatch:{src_ph}!={dst_ph}"
    else:
        for ph in re.findall(r"\{\d+(?::[^}]+)?\}", source):
            if ph not in translated:
                return False, f"missing_format_placeholder:{ph}"
        # Ensure stray unescaped braces aren't introduced
        for m in re.findall(r"##[A-Za-z0-9_ -]+", source):
            if m not in translated:
                return False, f"missing_imgui_id:{m}"

    # Verify printf tokens like %d, %.1f, %%
    for pf in re.findall(r"%(?:%|[0-9.]*[dfs])", source):
        if pf not in translated:
            return False, f"missing_printf:{pf}"

    return True, "ok"


def infer_job_hint(rel_path: str, glossary: dict[str, Any]) -> str | None:
    m = re.search(r"/([A-Z]{3})_Default\.PVP\.cs$", rel_path)
    if m:
        code = m.group(1)
        cn = glossary.get("jobs", {}).get(code)
        if cn:
            return f"{code} ({cn})"
    return None


def sample_related_examples(
    rel_path: str,
    translations: dict[str, Any],
    repo: Path,
    limit: int = 5,
) -> list[dict[str, str]]:
    """Gather up to `limit` existing verified translations from the same file (or global dictionary) as style examples."""
    examples: list[dict[str, str]] = []
    # Prefer file_overrides / interpolated from the same file
    for src_s, dst_s in list(translations.get("file_overrides", {}).get(rel_path, {}).items())[:limit]:
        examples.append({"en": src_s, "zh": dst_s})
    if len(examples) < limit:
        # Check which global strings appear in this file
        path = repo / rel_path
        if path.is_file():
            raw = read_text_clean(path)
            gmap = translations.get("strings", {})
            for tok in merge_concat(raw, parse_cs_string_literals(raw)):
                if tok.value in gmap:
                    examples.append({"en": tok.value, "zh": gmap[tok.value]})
                    if len(examples) >= limit:
                        break
    return examples[:limit]


def call_deepseek_batch(
    api_key: str,
    base_url: str,
    model: str,
    glossary: dict[str, Any],
    batch: list[dict[str, Any]],
) -> dict[str, str]:
    system_prompt = (
        "You are a senior Final Fantasy XIV (FFXIV) Simplified Chinese (CN) localization engineer "
        "maintaining the CN localization of the Dalamud PvP plugin 'PvP Solver' (forked from RotationSolverReborn).\n\n"
        "Strict rules:\n"
        "1. ALWAYS use the exact official FFXIV CN Lumina terminology from the glossary below. "
        "Never invent literal translations for official skills/statuses/zones (e.g., Standard-issue Elixir = 军用圣灵药, "
        "Guard = 防御, Purify = 净化, Recuperate = 自愈, Limit Break = 极限技, HP = 体力, MP = 魔力).\n"
        "2. Use the provided C# code_context, ui_site, job_hint, and same_file_examples to understand exact gameplay "
        "semantics and match the concise, natural Simplified Chinese UI tone.\n"
        "3. Preserve ALL technical tokens verbatim: slash commands (/pvpsolver, /pvs, /xllog, /statusoff), "
        "C# interpolation expressions inside {...}, format placeholders ({0}, {0:N0}), printf specifiers (%d, %%), "
        "ImGui ID suffixes (##...), brand names (PvP Solver, Rotation Solver, Dalamud, XIVLauncher, GitHub), and key names.\n"
        "4. For interpolated strings (is_interpolated=true), keep every `{...}` C# expression character-for-character identical.\n"
        "5. Respond ONLY with a valid JSON object matching: {\"translations\": {\"<id>\": \"<zh_cn>\"}}.\n\n"
        "Official FFXIV CN Glossary:\n"
        + json.dumps(glossary, ensure_ascii=False, indent=2)
    )

    user_payload = {"items": batch}
    req_body = json.dumps(
        {
            "model": model,
            "temperature": 0.1,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False, indent=2)},
            ],
        },
        ensure_ascii=False,
    ).encode("utf-8")

    url = base_url.rstrip("/") + "/chat/completions"
    req = urllib.request.Request(
        url,
        data=req_body,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "DalamudPlugins-PvPSolver-CN-Localizer/1.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=90) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    content = data["choices"][0]["message"]["content"]
    parsed = json.loads(content)
    return parsed.get("translations", {}) if isinstance(parsed, dict) else {}


def translate_missing_with_deepseek(
    repo: Path,
    untranslated: list[dict[str, Any]],
    translations: dict[str, Any],
    glossary: dict[str, Any],
    api_key: str,
    base_url: str,
    model: str,
    batch_size: int = 18,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Deduplicate untranslated strings, translate in context-rich batches, validate, and merge into translations."""
    # Deduplicate by (file if interp or short else '*', source, is_interpolated)
    unique_items: list[dict[str, Any]] = []
    seen: set[tuple[str, str, bool]] = set()
    for item in untranslated:
        scoped_file = item["file"] if (item["is_interpolated"] or len(item["source"]) <= SHORT_KEY_THRESHOLD) else "*"
        key = (scoped_file, item["source"], item["is_interpolated"])
        if key in seen:
            continue
        seen.add(key)
        entry = {
            "id": f"s{len(unique_items) + 1}",
            "file": item["file"],
            "ui_site": item["site"],
            "is_interpolated": item["is_interpolated"],
            "source": item["source"],
            "code_context": item["code_context"],
            "same_file_examples": sample_related_examples(item["file"], translations, repo, limit=5),
        }
        job_hint = infer_job_hint(item["file"], glossary)
        if job_hint:
            entry["job_hint"] = job_hint
        if item["is_interpolated"]:
            entry["required_placeholders"] = extract_interp_placeholders(item["source"])
        unique_items.append(entry)

    accepted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []

    for start in range(0, len(unique_items), batch_size):
        batch = unique_items[start : start + batch_size]
        try:
            result_map = call_deepseek_batch(api_key, base_url, model, glossary, batch)
        except (urllib.error.URLError, TimeoutError, KeyError, json.JSONDecodeError) as exc:
            for item in batch:
                rejected.append({"file": item["file"], "source": item["source"], "reason": f"api_error:{exc}"})
            continue

        for item in batch:
            zh = result_map.get(item["id"])
            if zh is None:
                rejected.append({"file": item["file"], "source": item["source"], "reason": "missing_in_response"})
                continue
            ok, reason = validate_ai_translation(item["source"], zh, item["is_interpolated"])
            if not ok:
                rejected.append({"file": item["file"], "source": item["source"], "candidate": zh, "reason": reason})
                continue

            # Persist into the appropriate bucket in translations.json
            if item["is_interpolated"]:
                translations.setdefault("interpolated", {}).setdefault(item["file"], {})[item["source"]] = zh
            elif len(item["source"]) <= SHORT_KEY_THRESHOLD:
                translations.setdefault("file_overrides", {}).setdefault(item["file"], {})[item["source"]] = zh
            else:
                translations.setdefault("strings", {})[item["source"]] = zh
            accepted.append({"file": item["file"], "site": item["ui_site"], "source": item["source"], "translated": zh})

    return accepted, rejected


def save_translations(path: Path, data: dict[str, Any]) -> None:
    ordered = {
        "meta": data.get("meta", {}),
        "strings": dict(sorted(data.get("strings", {}).items())),
        "file_overrides": {k: dict(sorted(v.items())) for k, v in sorted(data.get("file_overrides", {}).items()) if v},
        "interpolated": {k: dict(sorted(v.items())) for k, v in sorted(data.get("interpolated", {}).items()) if v},
    }
    path.write_text(json.dumps(ordered, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Localize PvP Solver source tree into Simplified Chinese.")
    parser.add_argument("--repo", required=True, help="Path to sparse clone of dajoey/lalalazy.")
    parser.add_argument("--translations", required=True, help="Path to translations.json.")
    parser.add_argument("--glossary", required=True, help="Path to glossary.json.")
    parser.add_argument("--translate-missing", action="store_true", help="Auto-translate missing UI strings via DeepSeek API.")
    parser.add_argument("--save-translations", help="Optional output path to persist newly learned translations (defaults to --translations).")
    parser.add_argument("--report", help="Optional JSON report output path.")
    parser.add_argument("--base-url", default=os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"), help="DeepSeek OpenAI-compatible API base URL.")
    parser.add_argument("--model", default=os.environ.get("DEEPSEEK_MODEL", "deepseek-chat"), help="DeepSeek model name.")
    parser.add_argument("--dry-run", action="store_true", help="Do not modify source files or save translations.")
    args = parser.parse_args()

    repo = Path(args.repo).resolve()
    trans_path = Path(args.translations).resolve()
    glossary_path = Path(args.glossary).resolve()
    save_path = Path(args.save_translations).resolve() if args.save_translations else trans_path

    translations = json.loads(trans_path.read_text(encoding="utf-8"))
    glossary = json.loads(glossary_path.read_text(encoding="utf-8"))

    # Stage 1: Structural patches
    patch_results = apply_structural_patches(repo, dry_run=args.dry_run)
    missed_patches = [p for p in patch_results if p["status"] in ("miss", "missing_file")]

    # Stage 2: Deterministic dictionary pass
    target_files = collect_target_files(repo, translations)
    total_replaced = 0
    untranslated: list[dict[str, Any]] = []
    for rel in target_files:
        count, missing = apply_dictionary_to_file(repo, rel, translations, dry_run=args.dry_run)
        total_replaced += count
        untranslated.extend(missing)

    # Stage 3: Optional DeepSeek AI auto-translation for newly discovered UI strings
    ai_accepted: list[dict[str, Any]] = []
    ai_rejected: list[dict[str, Any]] = []
    api_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    ai_skipped_reason: str | None = None

    if args.translate_missing and untranslated:
        if not api_key:
            ai_skipped_reason = "DEEPSEEK_API_KEY is not set"
        else:
            ai_accepted, ai_rejected = translate_missing_with_deepseek(
                repo=repo,
                untranslated=untranslated,
                translations=translations,
                glossary=glossary,
                api_key=api_key,
                base_url=args.base_url,
                model=args.model,
            )
            if ai_accepted and not args.dry_run:
                save_translations(save_path, translations)
                # Re-apply updated dictionary to affected files
                affected_files = sorted({item["file"] for item in ai_accepted})
                for rel in affected_files:
                    extra_count, _ = apply_dictionary_to_file(repo, rel, translations, dry_run=False)
                    total_replaced += extra_count

    # Recount any still-untranslated strings after Stage 3
    remaining_missing: list[dict[str, Any]] = []
    if not args.dry_run:
        for rel in target_files:
            _, missing = apply_dictionary_to_file(repo, rel, translations, dry_run=True)
            remaining_missing.extend(missing)
    else:
        remaining_missing = untranslated

    report = {
        "files_scanned": len(target_files),
        "strings_replaced": total_replaced,
        "structural_patches": patch_results,
        "missed_structural_patches": missed_patches,
        "untranslated_before_ai": len(untranslated),
        "ai_translated": ai_accepted,
        "ai_rejected": ai_rejected,
        "ai_skipped_reason": ai_skipped_reason,
        "remaining_untranslated": remaining_missing,
    }

    if args.report:
        report_path = Path(args.report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(
        f"[localize] scanned={len(target_files)} replaced={total_replaced} "
        f"patches_ok={len(patch_results) - len(missed_patches)}/{len(patch_results)} "
        f"missing_before_ai={len(untranslated)} ai_added={len(ai_accepted)} "
        f"ai_rejected={len(ai_rejected)} remaining={len(remaining_missing)}"
    )
    if missed_patches:
        print("[localize] WARNING missed structural patches:", [p["patch"] for p in missed_patches], file=sys.stderr)
    if ai_skipped_reason:
        print(f"[localize] INFO skipped AI translation: {ai_skipped_reason}", file=sys.stderr)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

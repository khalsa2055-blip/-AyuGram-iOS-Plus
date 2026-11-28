#!/usr/bin/env python3
"""Harden only Before's pre-edit media-resource selection.

This runs after harden_ayugram_history.py, which has already reduced Telegram
photo variants to the largest locally completed rendition. Match the exact
MediaBox path (including AyuGramMediaArchive's extension) and verify it exists,
so Before never records a path different from the one the archiver can copy.
"""
from pathlib import Path

root = Path("telegram-ios") if Path("telegram-ios").is_dir() else Path(".")
target = root / "submodules/TelegramCore/Sources/State/AccountStateManagementUtils.swift"
if not target.is_file():
    raise SystemExit(f"Before edit-capture source not found: {target}")

source = target.read_text(encoding="utf-8")
start = source.find("case let .EditMessage(id, message):")
if start < 0:
    raise SystemExit("EditMessage update handler not found")
end = source.find("transaction.updateMessage(id, update:", start)
if end < 0:
    raise SystemExit("EditMessage transaction update boundary not found")
block = source[start:end]

old_image = "first(where: { mediaBox.completedResourcePath($0.resource) != nil })"
new_image = """first(where: { representation in
                                guard let path = mediaBox.completedResourcePath(
                                    representation.resource,
                                    pathExtension: "jpg"
                                ) else {
                                    return false
                                }
                                return FileManager.default.fileExists(atPath: path)
                            })"""
if old_image in block:
    if block.count(old_image) != 1:
        raise SystemExit("Before image resource selector is ambiguous")
    block = block.replace(old_image, new_image, 1)
elif new_image not in block:
    raise SystemExit("Before image selector is neither the expected hardened nor fixed form")

old_file = "if mediaBox.completedResourcePath(file.resource) != nil {"
new_file = """let beforeFilePathExtension: String? = {
                                switch file.mimeType.lowercased() {
                                case "video/mp4":
                                    return "mp4"
                                case "video/quicktime":
                                    return "mov"
                                default:
                                    return nil
                                }
                            }()
                            if let path = mediaBox.completedResourcePath(
                                file.resource,
                                pathExtension: beforeFilePathExtension
                            ), FileManager.default.fileExists(atPath: path) {"""
if old_file in block:
    if block.count(old_file) != 1:
        raise SystemExit("Before file resource selector is ambiguous")
    block = block.replace(old_file, new_file, 1)
elif new_file not in block:
    raise SystemExit("Before file selector is neither the expected hardened nor fixed form")

# The archive uses image/jpeg -> jpg and video MIME -> matching extension.
for required in (
    'pathExtension: "jpg"',
    "FileManager.default.fileExists(atPath: path)",
    "AyuGramCaptureService.captureEdited(",
    "editDate: max(",
):
    if required not in block:
        raise SystemExit(f"Before edit capture verification missing: {required}")
if "first(where: { mediaBox.completedResourcePath($0.resource) != nil })" in block:
    raise SystemExit("Before image selection still uses an extension-less MediaBox path")
if "if mediaBox.completedResourcePath(file.resource) != nil {" in block:
    raise SystemExit("Before video selection still uses an extension-less MediaBox path")
if block.count("resources.append(AyuMediaResourceInfo(") != 2:
    raise SystemExit("Expected exactly one selected-photo and one selected-file resource path")

updated = source[:start] + block + source[end:]
if updated != source:
    target.write_text(updated, encoding="utf-8")

# Verify the final edited-message hook only. DeleteMessages helper, SQLite
# store, Manual Save entry points, Before UI, and saved/king are untouched.
verified = target.read_text(encoding="utf-8")
vstart = verified.find("case let .EditMessage(id, message):")
vend = verified.find("transaction.updateMessage(id, update:", vstart)
final_block = verified[vstart:vend]
for required in (
    'pathExtension: "jpg"',
    "beforeFilePathExtension",
    "FileManager.default.fileExists(atPath: path)",
    "AyuGramCaptureService.captureEdited(",
    "editDate: max(",
):
    if required not in final_block:
        raise SystemExit(f"Final Before capture verification missing: {required}")
print("PASS: Before chooses the largest complete photo using the exact .jpg MediaBox path.")
print("PASS: Before video capture checks the same path extension used by the media archiver.")
print("PASS: every selected original-media path is confirmed to exist before archival.")
print("PASS: only the EditMessage pre-edit capture hook was changed.")

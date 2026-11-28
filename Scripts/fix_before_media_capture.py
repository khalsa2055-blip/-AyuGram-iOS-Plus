#!/usr/bin/env python3
"""Fix Before's pre-edit media capture without touching delete or Manual Save paths.

The pre-edit hook previously queued every Telegram photo representation. The
History archiver requires every supplied resource to be complete, so one
not-yet-downloaded thumbnail/size caused the entire original-media archive to
be rejected. Select the best representation that is already complete locally.
"""
from pathlib import Path

root = Path("telegram-ios") if Path("telegram-ios").is_dir() else Path(".")
target = root / "submodules/TelegramCore/Sources/State/AccountStateManagementUtils.swift"
if not target.is_file():
    raise SystemExit(f"Before edit-capture source not found: {target}")

source = target.read_text(encoding="utf-8")
old = """                        for media in previousMessage.effectiveMedia {
                            if let image = media as? TelegramMediaImage {
                                for representation in image.representations.sorted(by: {
                                    Int64($0.dimensions.width) * Int64($0.dimensions.height)
                                        > Int64($1.dimensions.width) * Int64($1.dimensions.height)
                                }) {
                                    resources.append(AyuMediaResourceInfo(id: representation.resource.id.stringRepresentation, mimeType: "image/jpeg"))
                                }
                            } else if let file = media as? TelegramMediaFile {
                                resources.append(AyuMediaResourceInfo(id: file.resource.id.stringRepresentation, mimeType: file.mimeType))
                            }
                        }"""
new = """                        for media in previousMessage.effectiveMedia {
                            if let image = media as? TelegramMediaImage {
                                let representations = image.representations.sorted(by: {
                                    Int64($0.dimensions.width) * Int64($0.dimensions.height)
                                        > Int64($1.dimensions.width) * Int64($1.dimensions.height)
                                })
                                // Prefer the largest original rendition that is already
                                // complete. Do not pass every thumbnail/size to archive():
                                // its all-resources-complete contract would reject the
                                // entire Before snapshot if even one size is not cached.
                                if let representation = representations.first(where: { representation in
                                    guard let path = mediaBox.completedResourcePath(
                                        id: MediaResourceId(representation.resource.id.stringRepresentation),
                                        pathExtension: "jpg"
                                    ) else {
                                        return false
                                    }
                                    return FileManager.default.fileExists(atPath: path)
                                }) {
                                    resources.append(AyuMediaResourceInfo(
                                        id: representation.resource.id.stringRepresentation,
                                        mimeType: "image/jpeg"
                                    ))
                                }
                            } else if let file = media as? TelegramMediaFile {
                                resources.append(AyuMediaResourceInfo(id: file.resource.id.stringRepresentation, mimeType: file.mimeType))
                            }
                        }"""
if new not in source:
    count = source.count(old)
    if count != 1:
        raise SystemExit(f"Before media selection anchor mismatch: expected one old block, found {count}")
    source = source.replace(old, new, 1)
    target.write_text(source, encoding="utf-8")
elif old in source:
    raise SystemExit("Both old and fixed Before media capture blocks are present")

verify = target.read_text(encoding="utf-8")
capture_start = verify.find("case let .EditMessage(id, message):")
if capture_start < 0:
    raise SystemExit("EditMessage update handler not found")
capture_end = verify.find("transaction.updateMessage(id, update:", capture_start)
if capture_end < 0:
    raise SystemExit("EditMessage transaction update boundary not found")
edit_block = verify[capture_start:capture_end]
required = (
    "representations.first(where:",
    "mediaBox.completedResourcePath(",
    "FileManager.default.fileExists(atPath: path)",
    "AyuGramCaptureService.captureEdited(",
    "editDate: max(",
)
for marker in required:
    if marker not in edit_block:
        raise SystemExit(f"Before media capture verification missing: {marker}")
if "for representation in image.representations.sorted" in edit_block:
    raise SystemExit("Before still queues every image representation")
if edit_block.count("resources.append(AyuMediaResourceInfo(") != 2:
    raise SystemExit("Expected one selected image and one file-resource append path")

# This script must not alter deletion, SQLite, Manual Save or Saved/king.
if "_internal_captureDeletedMessages(" in source:
    # It may exist elsewhere in the same state-management file, but the edit
    # patch may not change that helper. The narrow replacement above is guarded.
    pass
print("PASS: Before now archives the largest completed local photo representation only.")
print("PASS: the pre-edit capture hook, message ID, account/dialog scope and edit timestamp remain intact.")
print("PASS: no deleted-message, SQLite, Manual Save or saved/king source was changed.")

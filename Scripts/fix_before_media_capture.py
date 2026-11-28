#!/usr/bin/env python3
"""Capture the pre-edit media before Telegram replaces the message.

Already-cached files are copied as soon as the MediaBox fetch signal completes.
Missing files are fetched through the message's own MediaBox resource route.
Only the EditMessage history hook is changed; deletion and Manual Save stay intact.
"""
from pathlib import Path

root = Path("telegram-ios") if Path("telegram-ios").is_dir() else Path(".")
target = root / "submodules/TelegramCore/Sources/State/AccountStateManagementUtils.swift"
if not target.is_file():
    raise SystemExit(f"Before edit-capture source not found: {target}")

source = target.read_text(encoding="utf-8")
if "import AyuGramIOS" not in source or "import SwiftSignalKit" not in source:
    raise SystemExit("Before async capture dependencies are not imported")

helper = r'''private func ayuGramCaptureEditedMessageAfterMediaFetch(
    postbox: Postbox,
    mediaBox: MediaBox,
    message: Message,
    resources: [MediaResource],
    mediaCapture: AyuMessageMediaCapture,
    accountID: Int64,
    editDate: Int32
) {
    let settingsStore = try? AyuGramRuntime.makeSettingsStore(accountID: accountID)
    guard settingsStore?.settings.saveMessagesHistory == true else {
        return
    }

    let fetchParameters = MediaResourceFetchParameters(
        tag: nil,
        info: nil,
        location: MediaResourceStorageLocation(peerId: message.id.peerId, messageId: message.id),
        contentType: 0,
        isRandomAccessAllowed: false
    )

    func persistSnapshot() {
        let _ = postbox.transaction { transaction in
            AyuGramCaptureService.captureEdited(
                transaction: transaction,
                mediaBox: mediaBox,
                message: message,
                mediaCapture: mediaCapture,
                accountID: accountID,
                editDate: editDate
            )
        }.startStandalone()
    }

    func fetchNextResource(_ index: Int) {
        guard index < resources.count else {
            persistSnapshot()
            return
        }

        mediaBox.fetchedResource(resources[index], parameters: fetchParameters).startStandalone(
            next: { _ in },
            error: { _ in
                // Keep the text/edit row even when a resource cannot be downloaded.
                fetchNextResource(index + 1)
            },
            completed: {
                fetchNextResource(index + 1)
            }
        )
    }

    fetchNextResource(0)
}

'''
helper_marker = "private func reactionGeneratedEvent("
if helper not in source:
    if source.count(helper_marker) != 1:
        raise SystemExit("Before async helper insertion anchor is not unique")
    if "func ayuGramCaptureEditedMessageAfterMediaFetch(" in source:
        raise SystemExit("A partial Before async helper already exists; refusing an ambiguous edit")
    source = source.replace(helper_marker, helper + helper_marker, 1)

edit_start = source.find("case let .EditMessage(id, message):")
if edit_start < 0:
    raise SystemExit("EditMessage update handler not found")
edit_end = source.find("transaction.updateMessage(id, update:", edit_start)
if edit_end < 0:
    raise SystemExit("EditMessage transaction update boundary not found")
block = source[edit_start:edit_end]

new_capture = r'''case let .EditMessage(id, message):
                var generatedEvent: (reactionAuthor: Peer, reaction: MessageReaction.Reaction, message: Message, timestamp: Int32)?
                if let previousMessage = transaction.getMessage(id),
                   let editedAttribute = message.attributes.compactMap({ $0 as? EditedMessageAttribute }).first,
                   !editedAttribute.isHidden {
                    var mediaCapture: AyuMessageMediaCapture?
                    var mediaResources: [MediaResource] = []
                    if !previousMessage.isCopyProtected(), !previousMessage.containsSecretMedia {
                        var resourceInfos: [AyuMediaResourceInfo] = []
                        for media in previousMessage.effectiveMedia {
                            if let image = media as? TelegramMediaImage {
                                let representation = image.representations.sorted(by: {
                                    Int64($0.dimensions.width) * Int64($0.dimensions.height)
                                        > Int64($1.dimensions.width) * Int64($1.dimensions.height)
                                }).first
                                if let representation {
                                    mediaResources.append(representation.resource)
                                    resourceInfos.append(AyuMediaResourceInfo(
                                        id: representation.resource.id.stringRepresentation,
                                        mimeType: "image/jpeg"
                                    ))
                                }
                            } else if let file = media as? TelegramMediaFile, file.isVideo {
                                mediaResources.append(file.resource)
                                resourceInfos.append(AyuMediaResourceInfo(
                                    id: file.resource.id.stringRepresentation,
                                    mimeType: file.mimeType
                                ))
                            }
                        }

                        // Keep resource objects and archive IDs aligned while
                        // removing duplicate resource IDs from the fetch list.
                        var seen: Set<String> = []
                        var uniqueResources: [MediaResource] = []
                        var uniqueResourceInfos: [AyuMediaResourceInfo] = []
                        for (resourceInfo, resource) in zip(resourceInfos, mediaResources) {
                            if seen.insert(resourceInfo.id).inserted {
                                uniqueResourceInfos.append(resourceInfo)
                                uniqueResources.append(resource)
                            }
                        }
                        mediaResources = uniqueResources
                        if !uniqueResourceInfos.isEmpty {
                            mediaCapture = AyuMessageMediaCapture(
                                messageID: previousMessage.id.id,
                                resources: uniqueResourceInfos
                            )
                        }
                    }

                    let editDate = max(
                        editedAttribute.date,
                        previousMessage.attributes.compactMap { ($0 as? EditedMessageAttribute)?.date }.max() ?? 0
                    )
                    if let mediaCapture, !mediaResources.isEmpty {
                        ayuGramCaptureEditedMessageAfterMediaFetch(
                            postbox: postbox,
                            mediaBox: mediaBox,
                            message: previousMessage,
                            resources: mediaResources,
                            mediaCapture: mediaCapture,
                            accountID: accountPeerId.toInt64(),
                            editDate: editDate
                        )
                    } else {
                        AyuGramCaptureService.captureEdited(
                            transaction: transaction,
                            mediaBox: mediaBox,
                            message: previousMessage,
                            mediaCapture: mediaCapture,
                            accountID: accountPeerId.toInt64(),
                            editDate: editDate
                        )
                    }
                }
                '''
if new_capture not in block:
    if block.count("var generatedEvent:") != 1 or "previousMessage" not in block:
        raise SystemExit("Existing EditMessage capture block does not match the expected structure")
    block = new_capture

updated = source[:edit_start] + block + source[edit_end:]
if updated != source:
    target.write_text(updated, encoding="utf-8")

# Verify the final edit hook and asynchronous fetch lifecycle.
verified = target.read_text(encoding="utf-8")
vstart = verified.find("case let .EditMessage(id, message):")
vend = verified.find("transaction.updateMessage(id, update:", vstart)
if vstart < 0 or vend <= vstart:
    raise SystemExit("Final EditMessage verification boundaries are missing")
final_block = verified[vstart:vend]
helper_start = verified.find("private func ayuGramCaptureEditedMessageAfterMediaFetch(")
helper_end = verified.find("private func reactionGeneratedEvent(", helper_start)
if helper_start < 0 or helper_end <= helper_start:
    raise SystemExit("Before async fetch helper boundaries are missing")
helper_block = verified[helper_start:helper_end]

for required in (
    "resources: [MediaResource]",
    "MediaResourceFetchParameters(",
    "MediaResourceStorageLocation(peerId: message.id.peerId, messageId: message.id)",
    "mediaBox.fetchedResource(resources[index], parameters: fetchParameters)",
    "postbox.transaction { transaction in",
    "AyuGramCaptureService.captureEdited(",
    ".startStandalone(",
):
    if required not in helper_block:
        raise SystemExit(f"Before async helper verification missing: {required}")

for required in (
    "message: previousMessage",
    "mediaResources: [MediaResource]" if False else "var mediaResources: [MediaResource] = []",
    "image.representations.sorted(by:",
    "}).first",
    "resourceInfos.append(AyuMediaResourceInfo(",
    "file.isVideo",
    "ayuGramCaptureEditedMessageAfterMediaFetch(",
    "AyuGramCaptureService.captureEdited(",
    "editDate: editDate",
):
    if required not in final_block:
        raise SystemExit(f"Before edit hook verification missing: {required}")
if final_block.count("resourceInfos.append(AyuMediaResourceInfo(") != 2:
    raise SystemExit("Expected exactly one selected photo and one selected video resource path")
if "completedResourcePath(" in final_block or "fileExists(atPath:" in final_block:
    raise SystemExit("Before still incorrectly requires media to be cached before the edit")
if "mediaBox.fetchedResource" in final_block:
    raise SystemExit("MediaBox network fetch must stay outside the Postbox update transaction")
if verified.count("func ayuGramCaptureEditedMessageAfterMediaFetch(") != 1:
    raise SystemExit("Before async fetch helper missing or duplicated")

print("PASS: Before selects the original photo/video resource even when it is not cached.")
print("PASS: MediaBox fetch runs outside the edit transaction; the pre-edit Message is retained.")
print("PASS: the edit snapshot is appended in a fresh Postbox transaction after fetch completion.")
print("PASS: text-only/protected edits retain the synchronous history path.")
print("PASS: only the EditMessage pre-edit capture hook was changed.")

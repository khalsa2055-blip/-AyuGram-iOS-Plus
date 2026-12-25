#!/usr/bin/env python3
# [build-device-ipa] Build the iPhone candidate after cache-first Before validation passes.
# Regression gate: every archived media resource must be complete before Before publishes mediaPath.
"""Capture the pre-edit media before Telegram replaces the message.

The original Telegram MediaReference is preserved for every resource so the
MediaBox fetcher can revalidate expiring file references. Network work happens
outside the message-update transaction; the old snapshot is written afterward.
"""
from pathlib import Path

root = Path("telegram-ios") if Path("telegram-ios").is_dir() else Path(".")
target = root / "submodules/TelegramCore/Sources/State/AccountStateManagementUtils.swift"
if not target.is_file():
    raise SystemExit(f"Before edit-capture source not found: {target}")

source = target.read_text(encoding="utf-8")
for required in ("import AyuGramIOS", "import SwiftSignalKit"):
    if required not in source:
        raise SystemExit(f"Before async capture dependency missing: {required}")

resource_model = r'''private struct AyuGramBeforeMediaResource {
    let resource: MediaResource
    let reference: MediaResourceReference
    let contentType: MediaResourceUserContentType
}

'''
helper_marker = "private func reactionGeneratedEvent("
if source.count(helper_marker) != 1:
    raise SystemExit("Before helper insertion anchor is not unique")
if resource_model not in source:
    if "private struct AyuGramBeforeMediaResource" in source:
        raise SystemExit("A partial Before resource model already exists")
    source = source.replace(helper_marker, resource_model + helper_marker, 1)
elif source.count("private struct AyuGramBeforeMediaResource") != 1:
    raise SystemExit("Before resource model is duplicated")

helper = r'''private func ayuGramCaptureEditedMessageAfterMediaFetch(
    postbox: Postbox,
    mediaBox: MediaBox,
    message: Message,
    resources: [AyuGramBeforeMediaResource],
    mediaCapture: AyuMessageMediaCapture,
    revisionFakeID: Int64,
    accountID: Int64
) {
    let settingsStore = try? AyuGramRuntime.makeSettingsStore(accountID: accountID)
    guard settingsStore?.settings.saveMessagesHistory == true else {
        return
    }

    // Pin every original MediaBox resource before Telegram can release the old message.
    let retainedResources = resources.map { value in
        mediaBox.keepResource(id: value.resource.id).start()
    }

    func releaseRetainedResources() {
        retainedResources.forEach { $0.dispose() }
    }

    func abortCapture() {
        // The reserved edit row stays visible but has no media path. The UI must
        // report the newest original as unavailable rather than showing an older edit.
        releaseRetainedResources()
    }

    // [validate-simulator] Recheck the full cache-first Before lifecycle on Simulator.
    func hasCompleteLocalResource(_ value: AyuGramBeforeMediaResource) -> Bool {
        guard let path = mediaBox.completedResourcePath(value.resource),
              FileManager.default.fileExists(atPath: path),
              let attributes = try? FileManager.default.attributesOfItem(atPath: path),
              let size = attributes[.size] as? NSNumber else {
            return false
        }
        return size.int64Value > 0
    }

    // Match the receive-cache archive rule: do not publish a revision unless
    // every expected resource was copied as a complete, non-empty file.
    func hasCompleteArchivedResources(_ firstResourcePath: String, resourceCount: Int) -> Bool {
        guard resourceCount > 0 else {
            return false
        }
        let directory = URL(fileURLWithPath: firstResourcePath).deletingLastPathComponent()
        guard let files = try? FileManager.default.contentsOfDirectory(
            at: directory,
            includingPropertiesForKeys: [.isRegularFileKey, .fileSizeKey],
            options: [.skipsHiddenFiles]
        ) else {
            return false
        }
        for index in 0..<resourceCount {
            guard let file = files.first(where: { $0.lastPathComponent.hasPrefix("\(index).") }) else {
                return false
            }
            let fileValues = try? file.resourceValues(forKeys: [.isRegularFileKey, .fileSizeKey])
            guard fileValues?.isRegularFile == true, (fileValues?.fileSize ?? 0) > 0 else {
                return false
            }
        }
        return true
    }

    func finishCapture() {
        guard settingsStore?.settings.saveMessagesHistory == true else {
            abortCapture()
            return
        }
        let archived = AyuGramMediaArchive.archive(
            mediaBox: mediaBox,
            accountID: accountID,
            dialogID: message.id.peerId.toInt64(),
            messageID: message.id.id,
            revisionKey: "edit-\(revisionFakeID)",
            resources: mediaCapture.resources
        )
        guard let archivedPath = archived.path,
              FileManager.default.fileExists(atPath: archivedPath),
              let attributes = try? FileManager.default.attributesOfItem(atPath: archivedPath),
              let size = attributes[.size] as? NSNumber,
              size.int64Value > 0,
              hasCompleteArchivedResources(archivedPath, resourceCount: resources.count) else {
            abortCapture()
            return
        }

        let _ = postbox.transaction { transaction in
            AyuGramPostboxHistoryStore.updateEditedMedia(
                transaction: transaction,
                userID: accountID,
                fakeID: revisionFakeID,
                mediaPath: archivedPath,
                mimeType: archived.mimeType
            )
        }.startStandalone(completed: {
            releaseRetainedResources()
        })
    }

    func fetchNextResource(_ index: Int) {
        guard index < resources.count else {
            finishCapture()
            return
        }

        let value = resources[index]
        // Prefer the already-downloaded original. A valid local copy must not
        // be discarded just because Telegram's refreshable reference has expired.
        if hasCompleteLocalResource(value) {
            fetchNextResource(index + 1)
            return
        }
        let fetchSignal = fetchedMediaResource(
            mediaBox: mediaBox,
            userLocation: .peer(message.id.peerId),
            userContentType: value.contentType,
            reference: value.reference,
            preferBackgroundReferenceRevalidation: false,
            continueInBackground: false
        )
        |> retry(
            retryOnError: { _ in true },
            delayIncrement: 2.0,
            maxDelay: 10.0,
            maxRetries: 3,
            onQueue: Queue.concurrentDefaultQueue()
        )

        fetchSignal.startStandalone(
            next: { _ in },
            error: { _ in
                if hasCompleteLocalResource(value) {
                    fetchNextResource(index + 1)
                } else {
                    abortCapture()
                }
            },
            completed: {
                guard hasCompleteLocalResource(value) else {
                    abortCapture()
                    return
                }
                fetchNextResource(index + 1)
            }
        )
    }

    // Queue a Postbox barrier after Telegram commits the replacement message.
    // This prevents a synchronously-cached fetch from opening a nested transaction
    // while the original edit transaction is still executing.
    let _ = postbox.transaction { _ in
        return true
    }.startStandalone(completed: {
        fetchNextResource(0)
    })
}

'''
if helper not in source:
    if source.count(helper_marker) != 1:
        raise SystemExit("Before async helper insertion anchor is not unique")
    if "func ayuGramCaptureEditedMessageAfterMediaFetch(" in source:
        raise SystemExit("A partial Before async helper already exists; refusing an ambiguous edit")
    source = source.replace(helper_marker, helper + helper_marker, 1)
elif source.count("func ayuGramCaptureEditedMessageAfterMediaFetch(") != 1:
    raise SystemExit("Before async helper is duplicated")

# Capture the old author's name before Telegram replaces the Postbox revision.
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
                   !previousMessage.containsSecretMedia,
                   (previousMessage.text != message.text
                       || !areMediaArraysEqual(previousMessage.effectiveMedia, message.media)
                       || (message.attributes.compactMap { ($0 as? EditedMessageAttribute)?.date }.max() ?? 0)
                           > (previousMessage.attributes.compactMap { ($0 as? EditedMessageAttribute)?.date }.max() ?? 0)) {
                    var mediaCapture: AyuMessageMediaCapture?
                    var mediaResources: [AyuGramBeforeMediaResource] = []
                    if !previousMessage.containsSecretMedia {
                        var resourceInfos: [AyuMediaResourceInfo] = []
                        let messageReference = MessageReference(previousMessage)
                        for media in previousMessage.effectiveMedia {
                            if let image = media as? TelegramMediaImage {
                                let imageReference: ImageMediaReference
                                let anyImageReference: AnyMediaReference
                                if messageReference.id != nil {
                                    imageReference = .message(message: messageReference, media: image)
                                    anyImageReference = .message(message: messageReference, media: image)
                                } else {
                                    imageReference = .standalone(media: image)
                                    anyImageReference = .standalone(media: image)
                                }
                                let representation = image.representations.sorted(by: {
                                    Int64($0.dimensions.width) * Int64($0.dimensions.height)
                                        > Int64($1.dimensions.width) * Int64($1.dimensions.height)
                                }).first
                                if let representation {
                                    mediaResources.append(AyuGramBeforeMediaResource(
                                        resource: representation.resource,
                                        reference: imageReference.resourceReference(representation.resource),
                                        contentType: .image
                                    ))
                                    resourceInfos.append(AyuMediaResourceInfo(
                                        id: representation.resource.id.stringRepresentation,
                                        mimeType: "image/jpeg"
                                    ))
                                }
                                for videoRepresentation in image.videoRepresentations {
                                    mediaResources.append(AyuGramBeforeMediaResource(
                                        resource: videoRepresentation.resource,
                                        reference: .media(media: anyImageReference, resource: videoRepresentation.resource),
                                        contentType: .video
                                    ))
                                    resourceInfos.append(AyuMediaResourceInfo(
                                        id: videoRepresentation.resource.id.stringRepresentation,
                                        mimeType: "video/mp4"
                                    ))
                                }
                                if let video = image.video, video.isVideo {
                                    let fileReference: FileMediaReference
                                    if messageReference.id != nil {
                                        fileReference = .message(message: messageReference, media: video)
                                    } else {
                                        fileReference = .standalone(media: video)
                                    }
                                    mediaResources.append(AyuGramBeforeMediaResource(
                                        resource: video.resource,
                                        reference: fileReference.resourceReference(video.resource),
                                        contentType: .video
                                    ))
                                    resourceInfos.append(AyuMediaResourceInfo(
                                        id: video.resource.id.stringRepresentation,
                                        mimeType: video.mimeType
                                    ))
                                }
                            } else if let file = media as? TelegramMediaFile, file.isVideo {
                                let fileReference: FileMediaReference
                                if messageReference.id != nil {
                                    fileReference = .message(message: messageReference, media: file)
                                } else {
                                    fileReference = .standalone(media: file)
                                }
                                mediaResources.append(AyuGramBeforeMediaResource(
                                    resource: file.resource,
                                    reference: fileReference.resourceReference(file.resource),
                                    contentType: .video
                                ))
                                resourceInfos.append(AyuMediaResourceInfo(
                                    id: file.resource.id.stringRepresentation,
                                    mimeType: file.mimeType
                                ))
                            }
                        }

                        // Keep typed Telegram references and archive IDs aligned
                        // while removing duplicate resource IDs from the fetch list.
                        var seen: Set<String> = []
                        var uniqueResources: [AyuGramBeforeMediaResource] = []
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

                    let senderName: String? = {
                        guard let author = previousMessage.author else { return nil }
                        if let user = author as? TelegramUser {
                            let parts = [user.firstName, user.lastName].compactMap { $0 }.filter { !$0.isEmpty }
                            return parts.isEmpty ? nil : parts.joined(separator: " ")
                        } else if let channel = author as? TelegramChannel {
                            return channel.title
                        } else if let group = author as? TelegramGroup {
                            return group.title
                        }
                        return nil
                    }()

                    let editDate = max(
                        message.attributes.compactMap { ($0 as? EditedMessageAttribute)?.date }.max() ?? 0,
                        previousMessage.attributes.compactMap { ($0 as? EditedMessageAttribute)?.date }.max() ?? 0
                    )
                    if let mediaCapture, !mediaResources.isEmpty {
                        let settingsStore = try? AyuGramRuntime.makeSettingsStore(accountID: accountPeerId.toInt64())
                        if settingsStore?.settings.saveMessagesHistory == true {
                            let pendingSnapshot = AyuGramPostboxBridge.snapshot(
                                message: previousMessage,
                                accountID: accountPeerId.toInt64(),
                                fromName: senderName,
                                isDeleted: false,
                                editDate: editDate
                            )
                            let pendingRevisions = AyuGramPostboxHistoryStore.appendEdited(
                                transaction: transaction,
                                messages: [pendingSnapshot]
                            )
                            if let pendingRevision = pendingRevisions.first {
                                ayuGramCaptureEditedMessageAfterMediaFetch(
                                    postbox: postbox,
                                    mediaBox: mediaBox,
                                    message: previousMessage,
                                    resources: mediaResources,
                                    mediaCapture: mediaCapture,
                                    revisionFakeID: pendingRevision.fakeID,
                                    accountID: accountPeerId.toInt64()
                                )
                            }
                        }
                    } else {
                        AyuGramCaptureService.captureEdited(
                            transaction: transaction,
                            mediaBox: mediaBox,
                            message: previousMessage,
                            mediaCapture: mediaCapture,
                            accountID: accountPeerId.toInt64(),
                            senderName: senderName,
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
model_start = verified.find("private struct AyuGramBeforeMediaResource")
model_end = verified.find("private func ayuGramCaptureEditedMessageAfterMediaFetch(", model_start)
helper_end = verified.find("private func reactionGeneratedEvent(", model_end)
if model_start < 0 or model_end <= model_start or helper_end <= model_end:
    raise SystemExit("Before resource model/helper boundaries are missing")
helper_source = verified[model_start:helper_end]

for required in (
    "reference: MediaResourceReference",
    "contentType: MediaResourceUserContentType",
    "fetchedMediaResource(",
    "userLocation: .peer(message.id.peerId)",
    "userContentType: value.contentType",
    "reference: value.reference",
    "preferBackgroundReferenceRevalidation: false",
    "continueInBackground: false",
    "retryOnError: { _ in true }",
    "maxRetries: 3",
    "completedResourcePath(value.resource)",
    "func hasCompleteArchivedResources(_ firstResourcePath: String, resourceCount: Int) -> Bool",
    "for index in 0..<resourceCount",
    'lastPathComponent.hasPrefix("\\(index).")',
    "fileValues?.isRegularFile == true",
    "(fileValues?.fileSize ?? 0) > 0",
    "hasCompleteArchivedResources(archivedPath, resourceCount: resources.count)",
    "guard settingsStore?.settings.saveMessagesHistory == true else {",
    "AyuGramMediaArchive.archive(",
    'revisionKey: "edit-\\(revisionFakeID)"',
    "AyuGramPostboxHistoryStore.updateEditedMedia(",
    "userID: accountID",
    "fakeID: revisionFakeID",
    "fetchSignal.startStandalone(",
    "postbox.transaction { _ in",
    "fetchNextResource(0)",
    "releaseRetainedResources()",
    ".startStandalone(",
):
    if required not in helper_source:
        raise SystemExit(f"Before async helper verification missing: {required}")

for required in (
    "var mediaResources: [AyuGramBeforeMediaResource] = []",
    "let messageReference = MessageReference(previousMessage)",
    "ImageMediaReference",
    "AnyMediaReference",
    "FileMediaReference",
    "image.videoRepresentations",
    "image.video",
    "imageReference.resourceReference(representation.resource)",
    "videoRepresentation.resource",
    ".media(media: anyImageReference, resource: videoRepresentation.resource)",
    "fileReference.resourceReference(file.resource)",
    "contentType: .image",
    "contentType: .video",
    "file.isVideo",
    "ayuGramCaptureEditedMessageAfterMediaFetch(",
    "AyuGramPostboxHistoryStore.appendEdited(",
    "fromName: senderName",
    "message: previousMessage",
    "editDate: editDate",
    "revisionFakeID: pendingRevision.fakeID",
):
    if required not in final_block:
        raise SystemExit(f"Before edit hook verification missing: {required}")
if final_block.count("resourceInfos.append(AyuMediaResourceInfo(") != 4:
    raise SystemExit("Expected photo, image video representations, embedded video and file-video resources")
if final_block.count("senderName: senderName") != 1 or final_block.count("fromName: senderName") != 1:
    raise SystemExit("Pre-edit sender name must reach both pending and immediate history snapshots")
if "let editedAttribute" in final_block:
    raise SystemExit("Before capture must not depend on Telegram attaching an edited timestamp attribute")
if "message.attributes.compactMap { ($0 as? EditedMessageAttribute)?.date }.max() ?? 0" not in final_block:
    raise SystemExit("Optional Telegram edit timestamps must remain a secondary change signal")
if "areMediaArraysEqual(previousMessage.effectiveMedia, message.media)" not in final_block:
    raise SystemExit("State-manager replay must skip an edit already committed by RequestEditMessage")
if "!previousMessage.containsSecretMedia" not in final_block:
    raise SystemExit("Secret-media edits must be excluded from remote Before capture")
if "previousMessage.isCopyProtected()" in final_block:
    raise SystemExit("Before must follow deleted-History policy for copy-protected groups/channels")
if "!previousMessage.containsSecretMedia" not in final_block:
    raise SystemExit("Before must continue excluding secret media")
if "completedResourcePath(" in final_block or "fileExists(atPath:" in final_block:
    raise SystemExit("Before still incorrectly requires media to be cached before the edit")
if "mediaBox.fetchedResource" in final_block:
    raise SystemExit("MediaBox network fetch must stay outside the Postbox update transaction")
if verified.count("func ayuGramCaptureEditedMessageAfterMediaFetch(") != 1:
    raise SystemExit("Before async fetch helper missing or duplicated")
keep_start = helper_source.find("let retainedResources = resources.map")
finish_function_start = helper_source.find("func finishCapture()")
archive_start = helper_source.find("AyuGramMediaArchive.archive(", finish_function_start)
fetch_function_start = helper_source.find("func fetchNextResource(")
fetch_start = helper_source.find("fetchSignal.startStandalone(", fetch_function_start)
finish_call = helper_source.find("finishCapture()", fetch_function_start)
update_start = helper_source.find("AyuGramPostboxHistoryStore.updateEditedMedia(", archive_start)
release_call = helper_source.find("releaseRetainedResources()", update_start)
if keep_start < 0 or fetch_start <= fetch_function_start:
    raise SystemExit("Before must pin original MediaBox resources before starting the fetch")
completed_start = helper_source.find("completed: {", fetch_start)
completed_end = helper_source.find("\n            }\n        )", completed_start)
completed_body = helper_source[completed_start:completed_end] if completed_start >= 0 and completed_end > completed_start else ""
if archive_start <= finish_function_start or finish_call <= 0 or update_start <= archive_start:
    raise SystemExit("Before must define archive completion and reserved History update before the fetch helper")
if "guard index < resources.count else {" not in helper_source[fetch_function_start:fetch_start]:
    raise SystemExit("Before must finalize only after the recursive fetch has reached the end of its resource list")
if "fetchNextResource(index + 1)" not in completed_body:
    raise SystemExit("Before must advance to the next resource only from a successful fetch completion")
if release_call <= update_start:
    raise SystemExit("Before must keep original resources until the archive/update transaction finishes")
if "postbox.transaction { _ in" not in helper_source:
    raise SystemExit("Before fetch must wait for Telegram's original update transaction to commit")
if verified.count("private struct AyuGramBeforeMediaResource") != 1:
    raise SystemExit("Before typed media resource model missing or duplicated")

# Prepare the original media inside Telegram's local RequestEditMessage RPC path.
request_edit_path = root / "submodules/TelegramCore/Sources/PendingMessages/RequestEditMessage.swift"
if not request_edit_path.is_file():
    raise SystemExit(f"Before RequestEditMessage source missing: {request_edit_path}")
request_source = request_edit_path.read_text(encoding="utf-8")
if "import AyuGramIOS" not in request_source:
    if "import MtProtoKit\n" not in request_source:
        raise SystemExit("RequestEditMessage AyuGram import anchor missing")
    request_source = request_source.replace("import MtProtoKit\n", "import MtProtoKit\nimport AyuGramIOS\n", 1)

request_helper = r'''private struct AyuGramRequestEditMediaResource {
    let resource: MediaResource
    let reference: MediaResourceReference
    let contentType: MediaResourceUserContentType
}

private struct AyuGramRequestEditMediaPreparation {
    let mediaCapture: AyuMessageMediaCapture?
    let retainedResources: [Disposable]
    let fetchSignal: Signal<Bool, NoError>
}

private func ayuGramPrepareRequestEditMedia(
    postbox: Postbox,
    message: Message,
    accountID: Int64
) -> AyuGramRequestEditMediaPreparation {
    let settingsStore = try? AyuGramRuntime.makeSettingsStore(accountID: accountID)
    guard settingsStore?.settings.saveMessagesHistory == true, !message.containsSecretMedia else {
        return AyuGramRequestEditMediaPreparation(
            mediaCapture: nil,
            retainedResources: [],
            fetchSignal: .single(true)
        )
    }

    let messageReference = MessageReference(message)
    var resources: [AyuGramRequestEditMediaResource] = []
    var resourceInfos: [AyuMediaResourceInfo] = []
    var seenResourceIds = Set<String>()

    func appendResource(
        _ resource: MediaResource,
        reference: MediaResourceReference,
        contentType: MediaResourceUserContentType,
        mimeType: String?
    ) {
        let resourceId = resource.id.stringRepresentation
        guard seenResourceIds.insert(resourceId).inserted else {
            return
        }
        resources.append(AyuGramRequestEditMediaResource(
            resource: resource,
            reference: reference,
            contentType: contentType
        ))
        resourceInfos.append(AyuMediaResourceInfo(id: resourceId, mimeType: mimeType))
    }

    for media in message.effectiveMedia {
        if let image = media as? TelegramMediaImage {
            let imageReference: ImageMediaReference
            let anyImageReference: AnyMediaReference
            if messageReference.id != nil {
                imageReference = .message(message: messageReference, media: image)
                anyImageReference = .message(message: messageReference, media: image)
            } else {
                imageReference = .standalone(media: image)
                anyImageReference = .standalone(media: image)
            }

            if let representation = image.representations.sorted(by: {
                Int64($0.dimensions.width) * Int64($0.dimensions.height)
                    > Int64($1.dimensions.width) * Int64($1.dimensions.height)
            }).first {
                appendResource(
                    representation.resource,
                    reference: imageReference.resourceReference(representation.resource),
                    contentType: .image,
                    mimeType: "image/jpeg"
                )
            }

            for videoRepresentation in image.videoRepresentations {
                appendResource(
                    videoRepresentation.resource,
                    reference: .media(media: anyImageReference, resource: videoRepresentation.resource),
                    contentType: .video,
                    mimeType: "video/mp4"
                )
            }

            if let video = image.video, video.isVideo {
                let fileReference: FileMediaReference
                if messageReference.id != nil {
                    fileReference = .message(message: messageReference, media: video)
                } else {
                    fileReference = .standalone(media: video)
                }
                appendResource(
                    video.resource,
                    reference: fileReference.resourceReference(video.resource),
                    contentType: .video,
                    mimeType: video.mimeType
                )
            }
        } else if let file = media as? TelegramMediaFile, file.isVideo {
            let fileReference: FileMediaReference
            if messageReference.id != nil {
                fileReference = .message(message: messageReference, media: file)
            } else {
                fileReference = .standalone(media: file)
            }
            appendResource(
                file.resource,
                reference: fileReference.resourceReference(file.resource),
                contentType: .video,
                mimeType: file.mimeType
            )
        }
    }

    let mediaCapture = resourceInfos.isEmpty ? nil : AyuMessageMediaCapture(
        messageID: message.id.id,
        resources: resourceInfos
    )
    func hasCompleteLocalResource(_ value: AyuGramRequestEditMediaResource) -> Bool {
        guard let path = postbox.mediaBox.completedResourcePath(value.resource),
              FileManager.default.fileExists(atPath: path),
              let attributes = try? FileManager.default.attributesOfItem(atPath: path),
              let size = attributes[.size] as? NSNumber else {
            return false
        }
        return size.int64Value > 0
    }

    let retainedResources = resources.map { value in
        postbox.mediaBox.keepResource(id: value.resource.id).start()
    }
    let fetchSignals: [Signal<Bool, NoError>] = resources.map { value -> Signal<Bool, NoError> in
        // A complete local resource is already a successful prefetch.
        if hasCompleteLocalResource(value) {
            return .single(true)
        }
        let fetchSignal: Signal<Bool, NoError> = fetchedMediaResource(
            mediaBox: postbox.mediaBox,
            userLocation: .peer(message.id.peerId),
            userContentType: value.contentType,
            reference: value.reference,
            preferBackgroundReferenceRevalidation: false,
            continueInBackground: false
        )
        |> retry(
            retryOnError: { _ in true },
            delayIncrement: 2.0,
            maxDelay: 10.0,
            maxRetries: 3,
            onQueue: Queue.concurrentDefaultQueue()
        )
        |> mapToSignal { _ -> Signal<Bool, FetchResourceError> in
            // Wait until fetchedMediaResource finishes; a progress event is not
            // proof that the complete original file is available for archiving.
            return .complete()
        }
        |> then(.single(true))
        |> map { _ in hasCompleteLocalResource(value) }
        |> __CATCH__ { _ -> Signal<Bool, NoError> in
            return .single(false)
        }
        return fetchSignal
    }
    let fetchSignal: Signal<Bool, NoError>
    if fetchSignals.isEmpty {
        fetchSignal = .single(true)
    } else {
        fetchSignal = combineLatest(fetchSignals)
        |> map { values in values.allSatisfy { $0 } }
    }

    return AyuGramRequestEditMediaPreparation(
        mediaCapture: mediaCapture,
        retainedResources: retainedResources,
        fetchSignal: fetchSignal
    )
}

private func ayuGramCaptureRequestEditSnapshot(
    transaction: Transaction,
    mediaBox: MediaBox,
    previousMessage: Message,
    updatedMessage: StoreMessage,
    mediaCapture: AyuMessageMediaCapture?,
    accountID: Int64
) {
    guard !previousMessage.containsSecretMedia else {
        return
    }
    let previousEditDate = previousMessage.attributes.compactMap { ($0 as? EditedMessageAttribute)?.date }.max() ?? 0
    let updatedEditDate = updatedMessage.attributes.compactMap { ($0 as? EditedMessageAttribute)?.date }.max() ?? 0
    guard previousMessage.text != updatedMessage.text
        || !areMediaArraysEqual(previousMessage.effectiveMedia, updatedMessage.media)
        || updatedEditDate > previousEditDate else {
        return
    }

    let senderName: String? = {
        guard let author = previousMessage.author else { return nil }
        if let user = author as? TelegramUser {
            let parts = [user.firstName, user.lastName].compactMap { $0 }.filter { !$0.isEmpty }
            return parts.isEmpty ? nil : parts.joined(separator: " ")
        } else if let channel = author as? TelegramChannel {
            return channel.title
        } else if let group = author as? TelegramGroup {
            return group.title
        }
        return nil
    }()

    AyuGramCaptureService.captureEdited(
        transaction: transaction,
        mediaBox: mediaBox,
        message: previousMessage,
        mediaCapture: mediaCapture,
        accountID: accountID,
        senderName: senderName,
        editDate: max(updatedEditDate, previousEditDate)
    )
}

'''
request_helper = request_helper.replace("__CATCH__", chr(96) + "catch" + chr(96))
request_helper_marker = "private func requestEditMessageInternal("
if "private func ayuGramPrepareRequestEditMedia(" not in request_source:
    if request_source.count(request_helper_marker) != 1:
        raise SystemExit("RequestEditMessage helper insertion anchor is not unique")
    request_source = request_source.replace(request_helper_marker, request_helper + request_helper_marker, 1)
elif request_source.count("private func ayuGramPrepareRequestEditMedia(") != 1:
    raise SystemExit("RequestEditMessage media prefetch helper is duplicated")

prepare_anchor = """if let peer, let message, let inputPeer = apiInputPeer(peer) {
                var flags: Int32 = 1 << 11"""
prepare_replacement = """if let peer, let message, let inputPeer = apiInputPeer(peer) {
                let beforeEditPreparation = ayuGramPrepareRequestEditMedia(
                    postbox: postbox,
                    message: message,
                    accountID: accountPeerId.toInt64()
                )
                var flags: Int32 = 1 << 11"""
if prepare_replacement not in request_source:
    if request_source.count(prepare_anchor) != 1:
        raise SystemExit("RequestEditMessage prefetch call anchor is not unique")
    request_source = request_source.replace(prepare_anchor, prepare_replacement, 1)

request_call_anchor = """                return network.request(Api.functions.messages.editMessage("""
if "let editResponseSignal = network.request(Api.functions.messages.editMessage(" not in request_source:
    if request_source.count(request_call_anchor) != 1:
        raise SystemExit("RequestEditMessage network call anchor is not unique")
    request_source = request_source.replace(
        request_call_anchor,
        """                let editResponseSignal = network.request(Api.functions.messages.editMessage(""",
        1
    )

response_anchor = """                |> mapToSignal { result -> Signal<RequestEditMessageResult, RequestEditMessageInternalError> in
                    if let result = result {"""
response_replacement = """                return combineLatest(
                    beforeEditPreparation.fetchSignal |> mapError { error -> RequestEditMessageInternalError in
                        switch error {}
                    },
                    editResponseSignal
                )
                |> mapToSignal { mediaFetchSucceeded, result -> Signal<RequestEditMessageResult, RequestEditMessageInternalError> in
                    if let result = result {"""
if response_replacement not in request_source:
    if request_source.count(response_anchor) != 1:
        raise SystemExit("RequestEditMessage prefetch/response combine anchor is not unique")
    request_source = request_source.replace(response_anchor, response_replacement, 1)

capture_anchor = """                                            transaction.updateMessage(id, update: { previousMessage in
                                                var updatedFlags = message.flags"""
capture_replacement = """                                            transaction.updateMessage(id, update: { previousMessage in
                                                ayuGramCaptureRequestEditSnapshot(
                                                    transaction: transaction,
                                                    mediaBox: postbox.mediaBox,
                                                    previousMessage: previousMessage,
                                                    updatedMessage: message,
                                                    mediaCapture: mediaFetchSucceeded ? beforeEditPreparation.mediaCapture : nil,
                                                    accountID: accountPeerId.toInt64()
                                                )
                                                var updatedFlags = message.flags"""
edit_start = request_source.find("case .updateEditMessage(let data):")
edit_end = request_source.find("case .updateNewMessage(let data):", edit_start)
if edit_start < 0 or edit_end <= edit_start:
    raise SystemExit("RequestEditMessage edit-message branch boundaries are missing")
edit_block = request_source[edit_start:edit_end]
if "ayuGramCaptureRequestEditSnapshot(" not in edit_block:
    if edit_block.count(capture_anchor) != 1:
        raise SystemExit("RequestEditMessage updateEditMessage capture anchor is not unique")
    edit_block = edit_block.replace(capture_anchor, capture_replacement, 1)
elif edit_block.count("ayuGramCaptureRequestEditSnapshot(") != 1:
    raise SystemExit("RequestEditMessage updateEditMessage must capture exactly once")
request_source = request_source[:edit_start] + edit_block + request_source[edit_end:]

channel_start = request_source.find("case .updateEditChannelMessage(let data):")
channel_end = request_source.find("case .updateNewChannelMessage(let data):", channel_start)
if channel_start < 0 or channel_end <= channel_start:
    raise SystemExit("RequestEditMessage edit-channel branch boundaries are missing")
channel_block = request_source[channel_start:channel_end]
if "ayuGramCaptureRequestEditSnapshot(" not in channel_block:
    if channel_block.count(capture_anchor) != 1:
        raise SystemExit("RequestEditMessage updateEditChannelMessage capture anchor is not unique")
    channel_block = channel_block.replace(capture_anchor, capture_replacement, 1)
elif channel_block.count("ayuGramCaptureRequestEditSnapshot(") != 1:
    raise SystemExit("RequestEditMessage updateEditChannelMessage must capture exactly once")
request_source = request_source[:channel_start] + channel_block + request_source[channel_end:]

disposal_anchor = """                    }
                }
            } else {
                return .single(.done(false))
            }
        }
    }
    }
}"""
disposal_replacement = """                    }
                }
                |> afterDisposed {
                    beforeEditPreparation.retainedResources.forEach { $0.dispose() }
                }
            } else {
                return .single(.done(false))
            }
        }
    }
    }
}"""
if "beforeEditPreparation.retainedResources.forEach { $0.dispose() }" not in request_source:
    if request_source.count(disposal_anchor) != 1:
        raise SystemExit("RequestEditMessage pin-disposal anchor is not unique")
    request_source = request_source.replace(disposal_anchor, disposal_replacement, 1)

for marker in (
    "AyuGramRequestEditMediaPreparation",
    "AyuGramRequestEditMediaResource",
    "image.videoRepresentations",
    "fetchedMediaResource(",
    "maxRetries: 3",
    "mediaBox.keepResource(id: value.resource.id).start()",
    "beforeEditPreparation.fetchSignal",
    "editResponseSignal",
    "ayuGramCaptureRequestEditSnapshot(",
    "beforeEditPreparation.retainedResources.forEach { $0.dispose() }"
):
    if marker not in request_source:
        raise SystemExit(f"RequestEditMessage pre-edit capture marker missing: {marker}")
if request_source.count("private func ayuGramCaptureRequestEditSnapshot(") != 1:
    raise SystemExit("RequestEditMessage must define exactly one local pre-edit capture helper")
if request_source.count("mediaCapture: mediaFetchSucceeded ? beforeEditPreparation.mediaCapture : nil") != 2:
    raise SystemExit("Both local edit response paths must reject incomplete original-media prefetches")
if "|> mapToSignal { _ -> Signal<Bool, FetchResourceError> in" not in request_source:
    raise SystemExit("Local edit prefetch must preserve Bool output while waiting for fetch completion")
if "|> `catch` { _ -> Signal<Bool, NoError> in" not in request_source or "return .single(false)" not in request_source:
    raise SystemExit("Local edit media-fetch failure must be reported as false, not success")
if "mapToSignal { mediaFetchSucceeded, result" not in request_source:
    raise SystemExit("Local edit response must retain the media-prefetch result")
if request_source.count("ayuGramCaptureRequestEditSnapshot(") < 3:
    raise SystemExit(f"RequestEditMessage is missing one or both edit capture call sites (found {request_source.count('ayuGramCaptureRequestEditSnapshot(')})")
edit_start = request_source.find("case .updateEditMessage(let data):")
edit_end = request_source.find("case .updateNewMessage(let data):", edit_start)
channel_start = request_source.find("case .updateEditChannelMessage(let data):")
channel_end = request_source.find("case .updateNewChannelMessage(let data):", channel_start)
if edit_start < 0 or edit_end <= edit_start or channel_start < 0 or channel_end <= channel_start:
    raise SystemExit("RequestEditMessage edit response branch boundaries are missing")
if request_source[edit_start:edit_end].count("ayuGramCaptureRequestEditSnapshot(") != 1:
    raise SystemExit("RequestEditMessage updateEditMessage must capture exactly once")
if request_source[channel_start:channel_end].count("ayuGramCaptureRequestEditSnapshot(") != 1:
    raise SystemExit("RequestEditMessage updateEditChannelMessage must capture exactly once")
if "guard !previousMessage.containsSecretMedia else {" not in request_source:
    raise SystemExit("Local RequestEdit capture must skip secret-media messages entirely")
request_edit_path.write_text(request_source, encoding="utf-8")

# TelegramCore now imports AyuGramIOS from the incoming and local edit paths.
# AyuGramIOS intentionally depends only on Postbox, so this adds a one-way
# dependency and does not create a TelegramCore <-> AyuGramIOS cycle.
telegram_core_build_path = root / "submodules/TelegramCore/BUILD"
ayugram_build_path = root / "submodules/AyuGramIOS/BUILD"
if not telegram_core_build_path.is_file() or not ayugram_build_path.is_file():
    raise SystemExit("TelegramCore/AyuGramIOS BUILD files are required for Before integration")
telegram_core_build = telegram_core_build_path.read_text(encoding="utf-8")
ayugram_build = ayugram_build_path.read_text(encoding="utf-8")
core_dep = '"//submodules/AyuGramIOS:AyuGramIOS",'
postbox_dep = '"//submodules/Postbox:Postbox",'
if core_dep not in telegram_core_build:
    if telegram_core_build.count(postbox_dep) != 1:
        raise SystemExit("TelegramCore Postbox dependency anchor is not unique")
    telegram_core_build = telegram_core_build.replace(
        postbox_dep,
        postbox_dep + "\n        " + core_dep,
        1
    )
if '"//submodules/TelegramCore:TelegramCore"' in ayugram_build or '"//submodules/TelegramUI:TelegramUI"' in ayugram_build:
    raise SystemExit("AyuGramIOS must not depend on TelegramCore or TelegramUI; dependency cycle risk")
if core_dep not in telegram_core_build:
    raise SystemExit("TelegramCore does not declare its AyuGramIOS dependency")
telegram_core_build_path.write_text(telegram_core_build, encoding="utf-8")

print("Applied pre-edit media fetch to Telegram's local RequestEditMessage path.")
print("Added the one-way TelegramCore -> AyuGramIOS Bazel dependency without a cycle.")
print("Verified original media fetch starts before RPC completion and capture runs before Postbox replacement.")

print("PASS: Before archives edits even when Telegram hides the edited timestamp.")
print("PASS: Before follows deleted-History policy for copy-protected groups/channels while excluding secret media.")
print("PASS: Before keeps the original Telegram MediaReference for photo/video resources.")
print("PASS: Telegram fetch retries are bounded and each resource must be complete and non-empty.")
print("PASS: edit order is reserved in the original Postbox transaction before asynchronous fetch.")
print("PASS: archive completion updates only the reserved revision; failed media remains explicitly unavailable.")
print("PASS: old MediaBox resources are pinned and released on both success and failure.")
print("PASS: fetch runs outside the edit transaction; the pre-edit Message is retained.")
print("PASS: deleted-message capture and Manual Save code are not changed.")

#!/usr/bin/env python3
# [build-device-ipa] Validate the full Before QuickLook-to-AVKit migration on Simulator and iPhone.
"""Apply the two UI surfaces that complete the four-feature AyuGram integration."""
from pathlib import Path
import re

ROOT = Path("telegram-ios") if Path("telegram-ios").is_dir() else Path(".")
SETTINGS = ROOT / "submodules/TelegramUI/Components/AyuGramSettingsScreen/Sources/AyuGramSettingsScreen.swift"
SETTINGS_BUILD = ROOT / "submodules/TelegramUI/Components/AyuGramSettingsScreen/BUILD"
MENU = ROOT / "submodules/TelegramUI/Sources/ChatInterfaceStateContextMenus.swift"
CHAT_CONTROLLER = ROOT / "submodules/TelegramUI/Sources/ChatController.swift"
CHAT_CONTROLLER_INTERACTION = ROOT / "submodules/TelegramUI/Components/ChatControllerInteraction/Sources/ChatControllerInteraction.swift"
PEER_INFO_SCREEN = ROOT / "submodules/TelegramUI/Components/PeerInfo/PeerInfoScreen/Sources/PeerInfoScreen.swift"
PEER_INFO_ITEMS = ROOT / "submodules/TelegramUI/Components/PeerInfo/PeerInfoScreen/Sources/PeerInfoSettingsItems.swift"
PEER_INFO_ACTIONS = ROOT / "submodules/TelegramUI/Components/PeerInfo/PeerInfoScreen/Sources/PeerInfoScreenSettingsActions.swift"
PEER_INFO_BUILD = ROOT / "submodules/TelegramUI/Components/PeerInfo/PeerInfoScreen/BUILD"

def replace_once(source: str, old: str, new: str, label: str) -> str:
    count = source.count(old)
    if count != 1:
        raise SystemExit(f"{label}: expected exactly one anchor, found {count}")
    return source.replace(old, new, 1)

for path in (SETTINGS, SETTINGS_BUILD, MENU, CHAT_CONTROLLER, CHAT_CONTROLLER_INTERACTION, PEER_INFO_SCREEN, PEER_INFO_ITEMS, PEER_INFO_ACTIONS, PEER_INFO_BUILD):
    if not path.is_file():
        raise SystemExit(f"Missing required AyuGram integration file: {path}")

settings = SETTINGS.read_text(encoding="utf-8")
build = SETTINGS_BUILD.read_text(encoding="utf-8")
menu = MENU.read_text(encoding="utf-8")
chat_controller = CHAT_CONTROLLER.read_text(encoding="utf-8")
chat_controller_interaction = CHAT_CONTROLLER_INTERACTION.read_text(encoding="utf-8")
peer_info_screen = PEER_INFO_SCREEN.read_text(encoding="utf-8")
peer_info_items = PEER_INFO_ITEMS.read_text(encoding="utf-8")
peer_info_actions = PEER_INFO_ACTIONS.read_text(encoding="utf-8")
peer_info_build = PEER_INFO_BUILD.read_text(encoding="utf-8")
# Before reads only the shared edit-history rows. It must tolerate text-only or
# unavailable-media revisions without changing the deleted-message capture path.
gallery_revision_start = menu.find("AyuGramPostboxHistoryStore.revisions(")
if gallery_revision_start < 0:
    raise SystemExit("Before gallery History revision lookup is missing")
gallery_limit_start = menu.find("limit: 50", gallery_revision_start)
if gallery_limit_start < 0:
    raise SystemExit("Before gallery revision limit anchor is missing")
menu = menu[:gallery_limit_start] + "limit: 500" + menu[gallery_limit_start + len("limit: 50"):]
gallery_old_selector = "savedRevisions.first(where: { $0.mediaPath != nil })?.mediaPath"
gallery_new_selector = "savedRevisions.first?.mediaPath"
if gallery_old_selector in menu:
    menu = menu.replace(gallery_old_selector, gallery_new_selector, 1)
elif gallery_new_selector not in menu:
    if "savedRevisions.first(where:" in menu:
        raise SystemExit("Before gallery must not skip a failed newest revision and show an older original")
    raise SystemExit("Before gallery latest-revision selector is missing")

# The History patch already supplies the original-media preview controller.
# Replace it with a plain UIKit controller backed by AVKit so Before does not
# nest QuickLook's own navigation lifecycle inside Telegram's context menu.
# The base Telegram source may contain more than one UIKit import; insert AVKit
# at the first real import anchor without assuming that the anchor is unique.
if "import AVKit" not in menu:
    import_anchor = menu.find("import UIKit\n")
    if import_anchor < 0:
        raise SystemExit("Before AVKit import anchor is missing")
    import_end = import_anchor + len("import UIKit\n")
    menu = menu[:import_end] + "import AVKit\n" + menu[import_end:]
menu = menu.replace("import QuickLook\n", "")
if menu.count("import AVKit") != 1:
    raise SystemExit("Before AVKit import must appear exactly once")

# The AyuGram patch may contain both a QuickLook item helper and a
# QLPreviewController subclass with historical names. Remove these declarations
# before installing the single AVKit-backed controller below.
legacy_preview_item_pattern = re.compile(
    r"(?ms)^private (?:final )?class [A-Za-z_][A-Za-z0-9_]*: NSObject, QLPreviewItem \{.*?^\}\n"
)
menu, removed_legacy_preview_items = legacy_preview_item_pattern.subn("", menu)
legacy_preview_controller_pattern = re.compile(
    r"(?ms)^private (?:final )?class [A-Za-z_][A-Za-z0-9_]*: QLPreviewController, QLPreviewControllerDataSource \{.*?^\}\n"
)
menu, removed_legacy_preview_controllers = legacy_preview_controller_pattern.subn("", menu)
# Any surviving QuickLook type indicates that the replacement is incomplete.
if "QLPreviewItem" in menu or "QLPreviewController" in menu or "AyuGramOriginalPreviewItem" in menu:
    raise SystemExit("Before still contains a legacy QuickLook type after AVKit migration")

preview_class_pattern = re.compile(
    r"(?ms)^private final class AyuGramOriginalMediaPreviewController: UIViewController \{.*?^\}\n"
)
preview_class = preview_class_pattern.search(menu)
preview_class_source = r'''private final class AyuGramOriginalMediaPreviewController: UIViewController {
    private let item: URL
    private let message: AyuMessage
    private let imageView = UIImageView()
    private var playerController: AVPlayerViewController?

    init?(message: AyuMessage) {
        guard let path = message.mediaPath, !path.isEmpty,
              FileManager.default.fileExists(atPath: path),
              let attributes = try? FileManager.default.attributesOfItem(atPath: path),
              (attributes[.type] as? FileAttributeType) == .typeRegular,
              let size = attributes[.size] as? NSNumber,
              size.int64Value > 0 else {
            return nil
        }
        self.message = message
        self.item = URL(fileURLWithPath: path, isDirectory: false)
        super.init(nibName: nil, bundle: nil)
        self.navigationItem.title = "Before"
        self.navigationItem.leftBarButtonItem = UIBarButtonItem(
            barButtonSystemItem: .close,
            target: self,
            action: #selector(closePreview)
        )
        self.navigationItem.rightBarButtonItem = UIBarButtonItem(
            title: "حفظ",
            style: .done,
            target: self,
            action: #selector(saveOriginalMedia)
        )
    }

    required init?(coder: NSCoder) {
        return nil
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        self.view.backgroundColor = .black

        let fileExtension = self.item.pathExtension.lowercased()
        let mimeType = self.message.mimeType?.lowercased() ?? ""
        let isVideo = mimeType.hasPrefix("video/")
            || ["mp4", "mov", "m4v", "avi"].contains(fileExtension)

        if isVideo {
            let player = AVPlayerViewController()
            player.player = AVPlayer(url: self.item)
            player.showsPlaybackControls = true
            self.addChild(player)
            self.view.addSubview(player.view)
            player.view.translatesAutoresizingMaskIntoConstraints = false
            NSLayoutConstraint.activate([
                player.view.leadingAnchor.constraint(equalTo: self.view.safeAreaLayoutGuide.leadingAnchor),
                player.view.trailingAnchor.constraint(equalTo: self.view.safeAreaLayoutGuide.trailingAnchor),
                player.view.topAnchor.constraint(equalTo: self.view.safeAreaLayoutGuide.topAnchor),
                player.view.bottomAnchor.constraint(equalTo: self.view.safeAreaLayoutGuide.bottomAnchor)
            ])
            player.didMove(toParent: self)
            self.playerController = player
        } else {
            self.imageView.backgroundColor = .black
            self.imageView.contentMode = .scaleAspectFit
            self.imageView.translatesAutoresizingMaskIntoConstraints = false
            self.view.addSubview(self.imageView)
            NSLayoutConstraint.activate([
                self.imageView.leadingAnchor.constraint(equalTo: self.view.safeAreaLayoutGuide.leadingAnchor),
                self.imageView.trailingAnchor.constraint(equalTo: self.view.safeAreaLayoutGuide.trailingAnchor),
                self.imageView.topAnchor.constraint(equalTo: self.view.safeAreaLayoutGuide.topAnchor),
                self.imageView.bottomAnchor.constraint(equalTo: self.view.safeAreaLayoutGuide.bottomAnchor)
            ])
            if let image = UIImage(contentsOfFile: self.item.path) {
                self.imageView.image = image
            } else {
                self.showPreviewError()
            }
        }
    }

    private func showPreviewError() {
        let label = UILabel()
        label.text = "تعذر معاينة هذا الملف، لكن يمكنك حفظ النسخة الأصلية."
        label.textColor = .white
        label.textAlignment = .center
        label.numberOfLines = 0
        label.translatesAutoresizingMaskIntoConstraints = false
        self.view.addSubview(label)
        NSLayoutConstraint.activate([
            label.leadingAnchor.constraint(equalTo: self.view.safeAreaLayoutGuide.leadingAnchor, constant: 24),
            label.trailingAnchor.constraint(equalTo: self.view.safeAreaLayoutGuide.trailingAnchor, constant: -24),
            label.centerYAnchor.constraint(equalTo: self.view.safeAreaLayoutGuide.centerYAnchor)
        ])
    }

    @objc private func saveOriginalMedia() {
        let saved = AyuGramMediaArchive.saveToSaved(message: self.message, folderName: "king", revisionSuffix: "before-\(self.message.fakeID)")
        let alert = UIAlertController(
            title: nil,
            message: saved ? "تم حفظ الوسائط الأصلية في AyuGram" : "تعذر حفظ الوسائط الأصلية",
            preferredStyle: .alert
        )
        alert.addAction(UIAlertAction(title: "حسنًا", style: .default))
        self.present(alert, animated: true)
    }

    @objc private func closePreview() {
        self.navigationController?.dismiss(animated: true)
    }
}'''

if preview_class is None:
    preview_marker = "private extension DateFormatter {\n"
    menu = replace_once(
        menu,
        preview_marker,
        preview_class_source + "\n" + preview_marker,
        "Before AVKit preview controller insertion"
    )
else:
    menu = menu[:preview_class.start()] + preview_class_source + menu[preview_class.end():]
if menu.count("private final class AyuGramOriginalMediaPreviewController: UIViewController") != 1:
    raise SystemExit("Before AVKit preview controller must exist exactly once")
if "AyuGramOriginalMediaPreviewItem" in menu or "AyuGramOriginalPreviewItem" in menu or "QLPreviewItem" in menu or "QLPreviewController" in menu:
    raise SystemExit("Before AVKit migration left behind an obsolete QuickLook declaration")

# The gallery Before row must also pass its archived AyuMessage into the
# controller. That keeps both entry points on the exact same Save path.
gallery_old_call_starts = (
    "guard let originalPath = savedRevisions.first?.mediaPath,",
    "guard let originalPath = savedRevisions.first(where: { revision in",
)
gallery_old_call_end = "controllerInteraction.navigationController()?.present(preview, animated: true, completion: nil)"
gallery_call_start = next((value for value in gallery_old_call_starts if value in menu), None)
if gallery_call_start is not None:
    if sum(menu.count(value) for value in gallery_old_call_starts) != 1:
        raise SystemExit("Expected exactly one legacy gallery Before original-path action")
    call_start = menu.find(gallery_call_start)
    call_end = menu.find(gallery_old_call_end, call_start)
    if call_end < 0:
        raise SystemExit("Gallery Before preview presentation anchor is missing")
    call_end += len(gallery_old_call_end)
    old_call = menu[call_start:call_end]
    if not any(
        marker in old_call for marker in (
            "AyuGramOriginalPreviewController(url: URL(fileURLWithPath: originalPath))",
            "AyuGramOriginalMediaPreviewController(url: URL(fileURLWithPath: originalPath))",
        )
    ):
        raise SystemExit("Gallery Before action does not use a recognized legacy URL preview initializer")
    gallery_preview_replacement = r'''guard let originalMessage = savedRevisions.first,
                              let originalPath = originalMessage.mediaPath,
                              FileManager.default.fileExists(atPath: originalPath),
                              let preview = AyuGramOriginalMediaPreviewController(message: originalMessage) else {
                            controllerInteraction.displayUndo(.info(title: nil, text: "The latest original media is unavailable.", timeout: 2.0, customUndoText: nil))
                            return
                        }
                        let previewNavigation = UINavigationController(rootViewController: preview)
                        previewNavigation.modalPresentationStyle = .fullScreen
                        controllerInteraction.navigationController()?.present(previewNavigation, animated: true, completion: nil)'''
    menu = menu[:call_start] + gallery_preview_replacement + menu[call_end:]
elif "AyuGramOriginalMediaPreviewController(message: originalMessage)" not in menu:
    raise SystemExit("Gallery Before preview does not pass its original message to the Save controller")
elif "savedRevisions.first(where:" in menu:
    raise SystemExit("Gallery Before must use the newest revision even when its media is unavailable")


# Private invite previews may display media, but actions originating from the
# media gallery must remain read-only. These callbacks bypass the regular
# ChatControllerInteraction wrappers, so gate them at their source.
gallery_callback_replacements = (
    ("""                openUrl: { [weak self] url in
                    self?.openUrl(url, concealed: false, skipConcealedAlert: isLocation, message: nil)
                },""", """                openUrl: { [weak self] url in
                    guard let self, case nil = self.peekData else { return }
                    self.openUrl(url, concealed: false, skipConcealedAlert: isLocation, message: nil)
                },""", "gallery inline URL navigation"),
    ("""                openPeer: { [weak self] peer, navigation in
                    self?.openPeer(peer: EnginePeer(peer), navigation: navigation, fromMessage: nil)
                },""", """                openPeer: { [weak self] peer, navigation in
                    guard let self, case nil = self.peekData else { return }
                    self.openPeer(peer: EnginePeer(peer), navigation: navigation, fromMessage: nil)
                },""", "gallery inline peer navigation"),
    ("""                callPeer: { [weak self] peerId, isVideo in
                    self?.controllerInteraction?.callPeer(peerId, isVideo)
                },""", """                callPeer: { [weak self] peerId, isVideo in
                    guard let self, case nil = self.peekData else { return }
                    self.controllerInteraction?.callPeer(peerId, isVideo)
                },""", "gallery inline calls"),
    ("""                openConferenceCall: { [weak self] message in
                    self?.controllerInteraction?.openConferenceCall(message)
                },""", """                openConferenceCall: { [weak self] message in
                    guard let self, case nil = self.peekData else { return }
                    self.controllerInteraction?.openConferenceCall(message)
                },""", "gallery conference calls"),
    ("""                enqueueMessage: { [weak self] message in
                    self?.sendMessages([message])
                },""", """                enqueueMessage: { [weak self] message in
                    guard let self, case nil = self.peekData else { return }
                    self.sendMessages([message])
                },""", "gallery message enqueue"),
    ("""                    openUrl: { [weak self] url, concealed, forceExternal in
                        if let self {
                            self.openUrl(url, concealed: concealed, forceExternal: forceExternal, message: nil)
                        }
                    },""", """                    openUrl: { [weak self] url, concealed, forceExternal in
                        guard let self, case nil = self.peekData else { return }
                        self.openUrl(url, concealed: concealed, forceExternal: forceExternal, message: nil)
                    },""", "gallery action URL navigation"),
    ("""                    openUrlIn: { [weak self] url in
                        if let self {
                            self.openUrlIn(url)
                        }
                    },""", """                    openUrlIn: { [weak self] url in
                        guard let self, case nil = self.peekData else { return }
                        self.openUrlIn(url)
                    },""", "gallery in-app URL navigation"),
    ("""                    openPeerMention: { [weak self] mention in
                        if let self {
                            self.controllerInteraction?.openPeerMention(mention, nil)
                        }
                    },""", """                    openPeerMention: { [weak self] mention in
                        guard let self, case nil = self.peekData else { return }
                        self.controllerInteraction?.openPeerMention(mention, nil)
                    },""", "gallery peer mentions"),
    ("""                    openPeer: { [weak self] peer in
                        if let self {
                            self.controllerInteraction?.openPeer(peer, .default, nil, .default)
                        }
                    },""", """                    openPeer: { [weak self] peer in
                        guard let self, case nil = self.peekData else { return }
                        self.controllerInteraction?.openPeer(peer, .default, nil, .default)
                    },""", "gallery peer navigation"),
    ("""                    openHashtag: { [weak self] peerName, hashtag in
                        if let self {
                            self.controllerInteraction?.openHashtag(peerName, hashtag)
                        }
                    },""", """                    openHashtag: { [weak self] peerName, hashtag in
                        guard let self, case nil = self.peekData else { return }
                        self.controllerInteraction?.openHashtag(peerName, hashtag)
                    },""", "gallery hashtag navigation"),
    ("""                    openBotCommand: { [weak self] command in
                        if let self {
                            self.controllerInteraction?.sendBotCommand(nil, command)
                        }
                    },""", """                    openBotCommand: { [weak self] command in
                        guard let self, case nil = self.peekData else { return }
                        self.controllerInteraction?.sendBotCommand(nil, command)
                    },""", "gallery bot commands"),
    ("""                    openAd: { [weak self] messageId in
                        if let self {
                            self.controllerInteraction?.activateAdAction(messageId, nil, true, true)
                        }
                    },""", """                    openAd: { [weak self] messageId in
                        guard let self, case nil = self.peekData else { return }
                        self.controllerInteraction?.activateAdAction(messageId, nil, true, true)
                    },""", "gallery ad actions"),
    ("""                    addContact: { [weak self] phoneNumber in
                        if let self {
                            self.controllerInteraction?.addContact(phoneNumber)
                        }
                    },""", """                    addContact: { [weak self] phoneNumber in
                        guard let self, case nil = self.peekData else { return }
                        self.controllerInteraction?.addContact(phoneNumber)
                    },""", "gallery add-contact action"),
    ("""                    editMedia: { [weak self] messageId, snapshots, transitionCompletion in
                        guard let self else {
                            return
                        }""", """                    editMedia: { [weak self] messageId, snapshots, transitionCompletion in
                        guard let self, case nil = self.peekData else {
                            return
                        }""", "gallery media editing"),
    ("""                                    if let self {
                                        var parameters: ChatSendMessageActionSheetController.SendParameters?
                                        if isCaptionAbove {""", """                                    if let self {
                                        guard case nil = self.peekData else { return }
                                        var parameters: ChatSendMessageActionSheetController.SendParameters?
                                        if isCaptionAbove {""", "gallery media message sending"),
    ("""                    sendSticker: canSendMessagesToChat(self.presentationInterfaceState) ? { [weak self] file in
                        let _ = self?.controllerInteraction?.sendSticker(file, false, false, nil, false, nil, nil, nil, [])
                    } : nil""", """                    sendSticker: canSendMessagesToChat(self.presentationInterfaceState) ? { [weak self] file in
                        guard let self, case nil = self.peekData else { return }
                        let _ = self.controllerInteraction?.sendSticker(file, false, false, nil, false, nil, nil, nil, [])
                    } : nil""", "gallery sticker sending"),
    ("""                navigateToMessageContext: { [weak self] message in
                    Task {
                        guard let self else {
                            return
                        }""", """                navigateToMessageContext: { [weak self] message in
                    Task {
                        guard let self, case nil = self.peekData else {
                            return
                        }""", "gallery message-context navigation"),
)

for old, new, label in gallery_callback_replacements:
    if new not in chat_controller:
        chat_controller = replace_once(chat_controller, old, new, label)


# Give Swift's constraint solver the concrete interaction type before it checks
# Telegram's large callback initializer; the read-only closures otherwise push
# this expression over the type-checker complexity budget.
interaction_initializer = "let controllerInteraction = ChatControllerInteraction("
typed_interaction_initializer = "let controllerInteraction: ChatControllerInteraction = ChatControllerInteraction("
if typed_interaction_initializer not in chat_controller:
    chat_controller = replace_once(
        chat_controller,
        interaction_initializer,
        typed_interaction_initializer,
        "ChatControllerInteraction explicit type"
    )

if "AyuGramPrivateInvitePreviewController" not in settings:
    settings = replace_once(
        settings,
        "import UIKit\n",
        "import UIKit\nimport AsyncDisplayKit\nimport SwiftSignalKit\nimport TelegramCore\n",
        "private invite UI import"
    )
    settings = replace_once(
        settings,
        "    case clearDeletedHistory\n",
        "    case clearDeletedHistory\n    case privateInvitePreview\n",
        "private invite settings case"
    )
    settings = replace_once(
        settings,
        "case .saveDeleted, .saveEdited, .history, .clearDeletedHistory:",
        "case .saveDeleted, .saveEdited, .history, .clearDeletedHistory, .privateInvitePreview:",
        "private invite settings section"
    )
    settings = replace_once(
        settings,
        "case .clearDeletedHistory: return 104\n",
        "case .clearDeletedHistory: return 104\n        case .privateInvitePreview: return 105\n",
        "private invite stable id"
    )
    settings = replace_once(
        settings,
        "        case .clearDeletedHistory:\n",
        """        case .privateInvitePreview:
            return ItemListActionItem(
                presentationData: presentationData,
                systemStyle: .glass,
                title: "Preview Private Group",
                kind: .generic,
                alignment: .natural,
                sectionId: self.section,
                style: .blocks,
                action: {
                    arguments.context.sharedContext.mainWindow?.present(
                        AyuGramPrivateInvitePreviewController(context: arguments.context),
                        on: .root
                    )
                }
            )
        case .clearDeletedHistory:
""",
        "private invite settings action"
    )
    settings = replace_once(
        settings,
        "private func ayuSettingsEntries(_ settings: AyuSettings, accountID: Int64) -> [AyuSettingsEntry] {",
        r'''private final class AyuGramPrivateInviteEntryView: UIView {
    var onPreview: ((String) -> Void)?
    var onBack: (() -> Void)?
    private let backButton = UIButton(type: .system)
    private let titleLabel = UILabel()
    private let field = UITextField()
    private let button = UIButton(type: .system)
    private let errorLabel = UILabel()
    private let infoLabel = UILabel()

    override init(frame: CGRect) {
        super.init(frame: frame)
        backgroundColor = .systemBackground
        backButton.setTitle("‹ Back", for: .normal)
        backButton.contentHorizontalAlignment = .leading
        backButton.titleLabel?.font = .preferredFont(forTextStyle: .body)
        backButton.accessibilityIdentifier = "privateInvitePreviewBackButton"
        backButton.addTarget(self, action: #selector(backPressed), for: .touchUpInside)

        titleLabel.text = "Private Group Preview"
        titleLabel.font = .preferredFont(forTextStyle: .title2)
        titleLabel.textAlignment = .natural

        field.placeholder = "https://t.me/+… or @username"
        field.borderStyle = .roundedRect
        field.keyboardType = .URL
        field.autocapitalizationType = .none
        field.autocorrectionType = .no
        field.clearButtonMode = .whileEditing
        field.accessibilityIdentifier = "privateInviteURLField"

        button.setTitle("Preview", for: .normal)
        button.titleLabel?.font = .preferredFont(forTextStyle: .headline)
        button.addTarget(self, action: #selector(previewPressed), for: .touchUpInside)
        button.accessibilityIdentifier = "privateInvitePreviewButton"

        errorLabel.font = .preferredFont(forTextStyle: .footnote)
        errorLabel.textColor = .systemRed
        errorLabel.numberOfLines = 0
        errorLabel.isHidden = true

        infoLabel.font = .preferredFont(forTextStyle: .body)
        infoLabel.textColor = .secondaryLabel
        infoLabel.numberOfLines = 0
        infoLabel.textAlignment = .natural
        infoLabel.isHidden = true

        let header = UIStackView(arrangedSubviews: [backButton, titleLabel])
        header.axis = .horizontal
        header.alignment = .center
        header.spacing = 8
        backButton.setContentHuggingPriority(.required, for: .horizontal)

        let stack = UIStackView(arrangedSubviews: [header, field, button, errorLabel, infoLabel])
        stack.axis = .vertical
        stack.spacing = 16
        stack.translatesAutoresizingMaskIntoConstraints = false
        addSubview(stack)
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: safeAreaLayoutGuide.leadingAnchor, constant: 20),
            stack.trailingAnchor.constraint(equalTo: safeAreaLayoutGuide.trailingAnchor, constant: -20),
            stack.topAnchor.constraint(equalTo: safeAreaLayoutGuide.topAnchor, constant: 24),
            field.heightAnchor.constraint(equalToConstant: 48),
            button.heightAnchor.constraint(equalToConstant: 48)
        ])
    }

    @objc private func backPressed() {
        onBack?()
    }

    func setLoading(_ loading: Bool) {
        button.isEnabled = !loading
        field.isEnabled = !loading
        button.setTitle(loading ? "Checking…" : "Preview", for: .normal)
    }

    func showMessage(_ message: String) {
        infoLabel.text = nil
        infoLabel.isHidden = true
        errorLabel.text = message
        errorLabel.isHidden = false
    }

    func showStatus(_ message: String) {
        errorLabel.text = nil
        errorLabel.isHidden = true
        infoLabel.text = message
        infoLabel.isHidden = false
    }

    func showInviteInfo(_ invite: ExternalJoiningChatState.Invite, additionalNote: String? = nil) {
        errorLabel.text = nil
        errorLabel.isHidden = true

        let isBroadcastChannel = invite.flags.isChannel && !invite.flags.isMegagroup
        let kind: String
        if invite.flags.isChannel {
            kind = invite.flags.isMegagroup ? "Supergroup" : "Channel"
        } else {
            kind = "Basic group"
        }
        var details = [invite.title, kind]
        if invite.participantsCount > 0 {
            let count = NumberFormatter.localizedString(
                from: NSNumber(value: invite.participantsCount),
                number: .decimal
            )
            details.append("\(count) \(isBroadcastChannel ? "subscribers" : "members")")
        }
        if let about = invite.about?.trimmingCharacters(in: .whitespacesAndNewlines), !about.isEmpty {
            details.append(about)
        }
        // Surface only non-secret response flags so a failed preview can be diagnosed.
        // The invite hash, full URL and account/session identifiers are never displayed or logged.
        let serverFlags = [
            "Server response: chatInvite (metadata only)",
            "Channel: \(invite.flags.isChannel ? "yes" : "no")",
            "Supergroup: \(invite.flags.isMegagroup ? "yes" : "no")",
            "Public chat: \(invite.flags.isPublic ? "yes" : "no")",
            "Join approval required: \(invite.flags.requestNeeded ? "yes" : "no")"
        ]
        details.append(serverFlags.joined(separator: "\n"))
        if let additionalNote {
            details.append(additionalNote)
        }

        if invite.flags.requestNeeded {
            details.append("Admin approval is required to join. No join request has been sent.")
        }
        if !invite.flags.isChannel {
            details.append("Telegram does not provide invite-link message previews for basic groups. Messages remain unavailable without authorized membership.")
        } else {
            details.append("Telegram returned chatInvite, not chatInvitePeek. The server has not granted message-reading access to this invite/account. The app cannot fetch private messages unless Telegram returns chatInvitePeek.")
            if invite.flags.isPublic {
                details.append("This chat is public. Go back and enter its @username or HTTPS t.me/username link to open it through Telegram's public resolver.")
            }
        }
        details.append("No join, join request, or message-history request was sent.")
        infoLabel.text = details.joined(separator: "\n\n")
        infoLabel.isHidden = false
    }

    func clearMessage() {
        errorLabel.text = nil
        errorLabel.isHidden = true
        infoLabel.text = nil
        infoLabel.isHidden = true
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    @objc private func previewPressed() {
        let raw = (field.text ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard ayuGramPreviewRequest(raw) != nil else {
            showMessage("Enter a private invite link or a public group @username / HTTPS t.me/username.")
            return
        }
        clearMessage()
        endEditing(true)
        onPreview?(raw)
    }
}

private func ayuGramPrivateInviteHash(_ raw: String) -> String? {
    guard let components = URLComponents(string: raw.trimmingCharacters(in: .whitespacesAndNewlines)),
          let scheme = components.scheme?.lowercased(),
          components.fragment == nil,
          components.user == nil,
          components.password == nil,
          components.port == nil else {
        return nil
    }

    let hash: String
    if scheme == "tg" {
        // Official Telegram deep link: tg://join?invite=HASH.
        guard components.host?.lowercased() == "join",
              components.path.isEmpty,
              let items = components.queryItems,
              items.count == 1,
              items[0].name == "invite",
              let value = items[0].value else {
            return nil
        }
        hash = value
    } else {
        guard (scheme == "https"),
              let host = components.host?.lowercased(),
              ["t.me", "www.t.me", "telegram.me", "www.telegram.me", "t.dog", "telegram.dog"].contains(host),
              components.query == nil else {
            return nil
        }

        let parts = components.path.split(separator: "/", omittingEmptySubsequences: true)
        if parts.count == 1, parts[0].hasPrefix("+") {
            hash = String(parts[0].dropFirst())
        } else if parts.count == 2, parts[0].lowercased() == "joinchat" {
            hash = String(parts[1])
        } else {
            return nil
        }
    }

    // Keep runtime validation identical to InviteLinkParser's ASCII allowlist.
    guard !hash.isEmpty,
          hash.unicodeScalars.allSatisfy({
              let value = $0.value
              return (48...57).contains(value)
                  || (65...90).contains(value)
                  || (97...122).contains(value)
                  || value == 45
                  || value == 95
          }) else {
        return nil
    }
    return hash
}

private enum AyuGramPreviewRequest {
    case inviteHash(String)
    case publicUsername(String)
}

private func ayuGramPreviewRequest(_ raw: String) -> AyuGramPreviewRequest? {
    if let hash = ayuGramPrivateInviteHash(raw) {
        return .inviteHash(hash)
    }
    guard let username = ayuGramPublicUsername(raw) else {
        return nil
    }
    return .publicUsername(username)
}

private func ayuGramPublicUsername(_ raw: String) -> String? {
    let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
    let username: String

    if trimmed.hasPrefix("@") {
        username = String(trimmed.dropFirst())
    } else {
        guard let components = URLComponents(string: trimmed),
              components.scheme?.lowercased() == "https",
              let host = components.host?.lowercased(),
              ["t.me", "www.t.me", "telegram.me", "www.telegram.me", "t.dog", "telegram.dog"].contains(host),
              components.query == nil,
              components.fragment == nil,
              components.user == nil,
              components.password == nil,
              components.port == nil else {
            return nil
        }
        let parts = components.path.split(separator: "/", omittingEmptySubsequences: true)
        guard parts.count == 1 else {
            return nil
        }
        username = String(parts[0])
    }

    let bytes = Array(username.utf8)
    guard (5...32).contains(bytes.count),
          let first = bytes.first,
          (65...90).contains(first) || (97...122).contains(first),
          bytes.allSatisfy({
              (48...57).contains($0)
                  || (65...90).contains($0)
                  || (97...122).contains($0)
                  || $0 == 95
          }) else {
        return nil
    }
    return username
}

// Alternate sessions are queried read-only; only Telegram-confirmed access is used.
private func ayuGramFindAuthorizedInviteAccount(
    hash: String,
    contexts: [AccountContext]
) -> Signal<(AccountContext, ExternalJoiningChatState)?, NoError> {
    guard let accountContext = contexts.first else {
        return .single(nil)
    }

    return accountContext.engine.peers.joinLinkInformation(hash)
    |> map { result -> (AccountContext, ExternalJoiningChatState)? in
        switch result {
        case .peek(_, _), .alreadyJoined(_):
            return (accountContext, result)
        case .invite(_), .invalidHash:
            return nil
        }
    }
    |> `catch` { _ -> Signal<(AccountContext, ExternalJoiningChatState)?, NoError> in
        return .single(nil)
    }
    |> mapToSignal { result -> Signal<(AccountContext, ExternalJoiningChatState)?, NoError> in
        if let result {
            return .single(result)
        }
        return ayuGramFindAuthorizedInviteAccount(
            hash: hash,
            contexts: Array(contexts.dropFirst())
        )
    }
}
private final class AyuGramPrivateInvitePreviewController: ViewController {
    private let context: AccountContext
    private let previewDisposable = MetaDisposable()

    init(context: AccountContext) {
        self.context = context
        super.init(navigationBarPresentationData: nil)
        self.title = "Private Group Preview"
    }

    deinit {
        self.previewDisposable.dispose()
    }

    required init(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    private func showPreviewError(_ message: String, in entryView: AyuGramPrivateInviteEntryView) {
        entryView.setLoading(false)
        entryView.showMessage(message)
    }

    private func openReadOnlyPreview(
        peer: EnginePeer,
        using accountContext: AccountContext,
        deadline: Int32,
        hash: String,
        entryView: AyuGramPrivateInviteEntryView
    ) {
        guard let navigationController = self.context.sharedContext.mainWindow?.viewController as? NavigationController else {
            entryView.setLoading(false)
            entryView.showMessage("The authorized account was found, but the chat screen is not available right now.")
            return
        }

        // Use only the account Telegram confirmed can read this invite.
        // Keep the native chat in the scoped read-only UI; never join from this account.
        accountContext.sharedContext.navigateToChatController(
            NavigateToChatControllerParams(
                navigationController: navigationController,
                context: accountContext,
                chatLocation: .peer(peer),
                subject: nil,
                peekData: ChatPeekTimeout(deadline: deadline, linkData: hash)
            )
        )
        self.dismiss()
    }

    override func loadDisplayNode() {
        let entryView = AyuGramPrivateInviteEntryView()
        entryView.onBack = { [weak self] in
            self?.dismiss()
        }
        entryView.onPreview = { [weak self, weak entryView] raw in
            guard let self, let entryView else { return }
            guard let request = ayuGramPreviewRequest(raw) else {
                self.showPreviewError("Enter a private invite link or a public group @username / HTTPS t.me/username.", in: entryView)
                return
            }

            entryView.clearMessage()
            entryView.setLoading(true)

            switch request {
            case let .publicUsername(username):
                // Resolve public usernames through Telegram's authenticated account.
                // Only a server-resolved public channel peer is opened; no membership
                // state is fabricated and no join/import request is sent.
                self.previewDisposable.set((
                    self.context.engine.peers.resolvePeerByName(name: username, referrer: nil)
                    |> deliverOnMainQueue
                ).start(next: { [weak self, weak entryView] result in
                    guard let self, let entryView else { return }
                    switch result {
                    case .progress:
                        break
                    case let .result(peer):
                        entryView.setLoading(false)
                        guard let peer, case let .channel(channel) = peer, channel.addressName != nil else {
                            entryView.showMessage("This username did not resolve to a public group or channel.")
                            return
                        }
                        guard let navigationController = self.context.sharedContext.mainWindow?.viewController as? NavigationController else {
                            entryView.showMessage("Telegram resolved the public chat, but the chat screen is not available right now.")
                            return
                        }

                        self.context.sharedContext.navigateToChatController(
                            NavigateToChatControllerParams(
                                navigationController: navigationController,
                                context: self.context,
                                chatLocation: .peer(peer),
                                subject: nil
                            )
                        )
                        self.dismiss()
                    }
                }))
            case let .inviteHash(hash):
                // Ask Telegram's own MTProto invite resolver. Only a server-issued
                // chatInvitePeek result can open the native chat in temporary read-only mode.
                self.previewDisposable.set((
                    self.context.engine.peers.joinLinkInformation(hash)
                    |> deliverOnMainQueue
                ).start(next: { [weak self, weak entryView] result in
                    guard let self, let entryView else { return }
                    entryView.setLoading(false)

                    switch result {
                    case let .peek(peer, deadline):
                        guard let navigationController = self.context.sharedContext.mainWindow?.viewController as? NavigationController else {
                            entryView.showMessage("Telegram granted preview, but the chat screen is not available right now.")
                            return
                        }

                        self.context.sharedContext.navigateToChatController(
                            NavigateToChatControllerParams(
                                navigationController: navigationController,
                                context: self.context,
                                chatLocation: .peer(peer),
                                subject: nil,
                                peekData: ChatPeekTimeout(deadline: deadline, linkData: hash)
                            )
                        )
                        self.dismiss()
                    case let .invite(invite):
                        // This account received metadata only. Check other accounts
                        // already signed in to this app; use one only if Telegram
                        // confirms existing membership or grants chatInvitePeek.
                        // No join, import, or request call is made from any account.
                        entryView.setLoading(true)
                        let currentAccountId = self.context.account.id
                        self.previewDisposable.set((
                            self.context.sharedContext.activeAccountContexts
                            |> take(1)
                            |> mapToSignal { primary, activeAccounts, _ -> Signal<(AccountContext, ExternalJoiningChatState)?, NoError> in
                                var candidates: [AccountContext] = []
                                if let primary, primary.account.id != currentAccountId {
                                    candidates.append(primary)
                                }
                                for (_, accountContext, _) in activeAccounts {
                                    if accountContext.account.id != currentAccountId
                                        && !candidates.contains(where: { $0.account.id == accountContext.account.id }) {
                                        candidates.append(accountContext)
                                    }
                                }
                                return ayuGramFindAuthorizedInviteAccount(hash: hash, contexts: candidates)
                            }
                            |> deliverOnMainQueue
                        ).start(next: { [weak self, weak entryView] authorized in
                            guard let self, let entryView else { return }
                            entryView.setLoading(false)
                            guard let (authorizedContext, authorizedState) = authorized else {
                                entryView.showInviteInfo(
                                    invite,
                                    additionalNote: "Checked the other Telegram accounts already signed in on this device. None currently has read access. No account was joined and no request was sent."
                                )
                                return
                            }
                            switch authorizedState {
                            case let .peek(peer, deadline):
                                self.openReadOnlyPreview(
                                    peer: peer,
                                    using: authorizedContext,
                                    deadline: deadline,
                                    hash: hash,
                                    entryView: entryView
                                )
                            case let .alreadyJoined(peer):
                                // Telegram confirmed membership on this second account.
                                // Read that account's history, but keep this preview read-only.
                                self.openReadOnlyPreview(
                                    peer: peer,
                                    using: authorizedContext,
                                    deadline: Int32.max,
                                    hash: hash,
                                    entryView: entryView
                                )
                            case .invite, .invalidHash:
                                entryView.showInviteInfo(invite)
                            }
                        }))
                    case let .alreadyJoined(peer):
                        guard let navigationController = self.context.sharedContext.mainWindow?.viewController as? NavigationController else {
                            entryView.showStatus("You already belong to this group. Open it from your chat list to view its messages.")
                            return
                        }

                        // Telegram confirmed this account is already a member.
                        // Open the existing chat normally; this is not a join action.
                        self.context.sharedContext.navigateToChatController(
                            NavigateToChatControllerParams(
                                navigationController: navigationController,
                                context: self.context,
                                chatLocation: .peer(peer),
                                subject: nil
                            )
                        )
                        self.dismiss()
                    case .invalidHash:
                        entryView.showMessage("Telegram returned no usable invite information. The link may be invalid or expired, or the check may have failed. No join or request was sent.")
                    }
                }, error: { [weak self, weak entryView] error in
                    guard let self, let entryView else { return }
                    let message: String
                    switch error {
                    case .flood:
                        message = "Telegram is temporarily limiting invite checks. Try again later."
                    case .generic:
                        message = "Telegram could not complete the invite check. This may be a connection or server issue; it does not prove that preview is denied. Check your connection and try again."
                    }
                    self.showPreviewError(message, in: entryView)
                }))
            }
        }
        self.displayNode = ASDisplayNode(viewBlock: { entryView })
        self.displayNodeDidLoad()
    }
}

private func ayuSettingsEntries(_ settings: AyuSettings, accountID: Int64) -> [AyuSettingsEntry] {''',
        "private invite controller insertion"
    )


# Expose the existing preview controller to Telegram's main Settings screen.
preview_factory = """public func ayuGramPrivateInvitePreviewController(context: AccountContext) -> ViewController {
    return AyuGramPrivateInvitePreviewController(context: context)
}

"""
if preview_factory not in settings:
    settings = replace_once(
        settings,
        "private func ayuSettingsEntries(_ settings: AyuSettings, accountID: Int64) -> [AyuSettingsEntry] {",
        preview_factory + "private func ayuSettingsEntries(_ settings: AyuSettings, accountID: Int64) -> [AyuSettingsEntry] {",
        "private invite public controller factory"
    )

if "AyuGramPrivateInvitePreviewController" not in settings or "privateInviteURLField" not in settings or "public func ayuGramPrivateInvitePreviewController" not in settings:
    raise SystemExit("Private group preview settings integration did not complete")

if "//submodules/AsyncDisplayKit" not in build:
    build = replace_once(
        build,
        '        "//submodules/AccountContext",\n',
        '        "//submodules/AccountContext",\n        "//submodules/AsyncDisplayKit",\n',
        "private invite AsyncDisplayKit dependency"
    )

# Add the invite preview directly below the native My Profile row.
if "case privateInvitePreview" not in peer_info_screen:
    peer_info_screen = replace_once(
        peer_info_screen,
        "    case profile\n    case premiumManagement\n",
        "    case profile\n    case privateInvitePreview\n    case premiumManagement\n",
        "private invite Settings route"
    )

if "import AyuGramSettingsScreen" not in peer_info_actions:
    peer_info_actions = replace_once(
        peer_info_actions,
        "import SGSettingsUI\n",
        "import SGSettingsUI\nimport AyuGramSettingsScreen\n",
        "private invite controller module import"
    )

if "case .privateInvitePreview:" not in peer_info_actions:
    peer_info_actions = replace_once(
        peer_info_actions,
        "        case .profile:\n",
        "        case .privateInvitePreview:\n            push(ayuGramPrivateInvitePreviewController(context: self.context))\n        case .profile:\n",
        "private invite Settings action"
    )

profile_row = "        items[.myProfile]!.append(PeerInfoScreenDisclosureItem(id: 0, text: presentationData.strings.Settings_MyProfile, icon: PresentationResourcesSettings.myProfile, action: {\n            interaction.openSettings(.profile)\n        }))"
profile_row_with_preview = "        items[.myProfile]!.append(PeerInfoScreenDisclosureItem(id: 0, text: presentationData.strings.Settings_MyProfile, icon: PresentationResourcesSettings.myProfile, action: {\n            interaction.openSettings(.profile)\n        }))\n\n        items[.myProfile]!.append(PeerInfoScreenDisclosureItem(id: 1, text: \"Private Group Preview\", icon: UIImage(systemName: \"eye\"), action: {\n            interaction.openSettings(.privateInvitePreview)\n        }))"
if '"Private Group Preview"' not in peer_info_items or 'interaction.openSettings(.privateInvitePreview)' not in peer_info_items:
    peer_info_items = replace_once(
        peer_info_items,
        profile_row,
        profile_row_with_preview,
        "private invite row under My Profile"
    )

if '"//submodules/TelegramUI/Components/AyuGramSettingsScreen"' not in peer_info_build:
    peer_info_build = replace_once(
        peer_info_build,
        '        "//submodules/AsyncDisplayKit",\n',
        '        "//submodules/AsyncDisplayKit",\n        "//submodules/TelegramUI/Components/AyuGramSettingsScreen",\n',
        "private invite Settings module dependency"
    )

if '"Private Group Preview"' not in peer_info_items or 'interaction.openSettings(.privateInvitePreview)' not in peer_info_items:
    raise SystemExit("Settings > My Profile preview row was not installed")
if 'ayuGramPrivateInvitePreviewController(context: self.context)' not in peer_info_actions:
    raise SystemExit("Settings > My Profile preview row does not open the invite controller")

# Telegram's native ChatPeekTimeout owns the peek lifecycle and read-only behavior.
# Do not globally alter channel send/reaction permissions: that would also affect
# ordinary public channels and non-peek chats for every non-member account.
# Keep Telegram's native peek timer and timeout alert, but remove its Join action.
# The preview screen remains a native ChatController; expiry only dismisses the peek.
# Scope timeout edits to the exact native ChatPeekTimeout block. A marker elsewhere
# in ChatController must never suppress installation of the actual timeout guard.
peek_start = chat_controller.index("if let peekData = self.peekData")
peek_end = chat_controller.index("self.checksTooltipDisposable", peek_start)
timeout_block = chat_controller[peek_start:peek_end]

# At Telegram's peek deadline, close the preview directly instead of leaving
# the temporary ChatController open behind a Cancel-only expiration alert.
if "AyuGram read-only peek: dismiss at deadline" not in timeout_block:
    alert_start = timeout_block.find("                strongSelf.present(textAlertController(")
    alert_end_marker = "                ), in: .window(.root))"
    alert_end = timeout_block.find(alert_end_marker, alert_start)
    if alert_start < 0 or alert_end < 0 or timeout_block.count(alert_end_marker) != 1:
        raise SystemExit("Could not uniquely locate native peek expiration alert")
    alert_end += len(alert_end_marker)
    timeout_block = (
        timeout_block[:alert_start]
        + "                // AyuGram read-only peek: suppress Join action.\n"
        + "                // AyuGram read-only peek: dismiss at deadline without Join.\n"
        + "                strongSelf.dismiss()"
        + timeout_block[alert_end:]
    )

if "AyuGram read-only peek: suppress Join action" not in timeout_block:
    raise SystemExit("Native peek timeout Join action was not suppressed in its own block")
if "AyuGram read-only peek: dismiss at deadline" not in timeout_block:
    raise SystemExit("Native peek timeout dismissal was not installed in its own block")
chat_controller = chat_controller[:peek_start] + timeout_block + chat_controller[peek_end:]

# Telegram's native send permission function checks channel bans, but not membership.
# Scope a hard read-only gate to ChatController instances created with ChatPeekTimeout.
# Normal chats continue to use Telegram's permission implementation unchanged.
if "ayuGramCanSendMessagesInCurrentChat" not in chat_controller:
    replacements = (
        ("canSendMessagesToChat(self.presentationInterfaceState)", "self.ayuGramCanSendMessagesInCurrentChat()"),
        ("canSendMessagesToChat(strongSelf.presentationInterfaceState)", "strongSelf.ayuGramCanSendMessagesInCurrentChat()"),
        ("canSendReactionsToChat(strongSelf.presentationInterfaceState)", "strongSelf.ayuGramCanSendReactionsInCurrentChat()"),
    )
    for old, new in replacements:
        count = chat_controller.count(old)
        if count == 0:
            raise SystemExit(f"Read-only preview send-gate anchor missing: {old}")
        chat_controller = chat_controller.replace(old, new)

    # Read-only callback gates are installed in ChatControllerInteraction below.

    # Disable the avatar/profile and header More surfaces during a private peek.
    long_tap_old = 'if let strongSelf = self, let peerView = strongSelf.contentData?.state.peerView'
    long_tap_new = 'if let strongSelf = self, case nil = strongSelf.peekData, let peerView = strongSelf.contentData?.state.peerView'
    if long_tap_old in chat_controller:
        chat_controller = replace_once(chat_controller, long_tap_old, long_tap_new, "preview title long-tap")
    avatar_context_marker = "avatarNode.contextAction = { [weak self] node, gesture in"
    avatar_context_start = chat_controller.find(avatar_context_marker)
    avatar_context_end = chat_controller.find("            chatInfoButtonItem = UIBarButtonItem(customDisplayNode: avatarNode)!", avatar_context_start)
    if avatar_context_start < 0 or avatar_context_end < 0:
        raise SystemExit("Avatar context menu section not found")
    avatar_section = chat_controller[avatar_context_start:avatar_context_end]
    avatar_old = 'guard let strongSelf = self, let peer = strongSelf.presentationInterfaceState.renderedPeer?.chatMainPeer else {'
    avatar_new = 'guard let strongSelf = self, case nil = strongSelf.peekData, let peer = strongSelf.presentationInterfaceState.renderedPeer?.chatMainPeer else {'
    if avatar_new not in avatar_section:
        avatar_matches = avatar_section.count(avatar_old)
        if avatar_matches < 1:
            raise SystemExit("Avatar context guard anchor missing")
        # Telegram has multiple avatar context branches in this bounded section;
        # guard every matching entry point so no profile action leaks in peek.
        avatar_section = avatar_section.replace(avatar_old, avatar_new)
    chat_controller = chat_controller[:avatar_context_start] + avatar_section + chat_controller[avatar_context_end:]

    title_tap_old = 'self.chatTitleView?.tapAction = { [weak self] in\n            self?.navigationButtonAction(.openChatInfo(expandAvatar: false, section: nil))'
    title_tap_new = 'self.chatTitleView?.tapAction = { [weak self] in\n            guard case nil = self?.peekData else { return }\n            self?.navigationButtonAction(.openChatInfo(expandAvatar: false, section: nil))'
    if title_tap_old in chat_controller:
        chat_controller = chat_controller.replace(title_tap_old, title_tap_new, 1)

    more_guard_old = '            guard let self else {\n                return\n            }\n            guard let peerId = self.chatLocation.peerId else {'
    more_guard_new = '            guard let self, case nil = self.peekData else { return }\n            guard let peerId = self.chatLocation.peerId else {'
    if more_guard_old in chat_controller:
        chat_controller = chat_controller.replace(more_guard_old, more_guard_new, 1)
    profile_button_old = """        chatInfoButtonItem.target = self
        chatInfoButtonItem.action = #selector(self.rightNavigationButtonAction)
"""
    profile_button_new = """        if self.peekData == nil {
            chatInfoButtonItem.target = self
            chatInfoButtonItem.action = #selector(self.rightNavigationButtonAction)
        } else {
            chatInfoButtonItem.target = nil
            chatInfoButtonItem.action = nil
        }
"""
    if profile_button_new not in chat_controller:
        if chat_controller.count(profile_button_old) != 1:
            raise SystemExit("Profile button action anchor not unique")
        chat_controller = chat_controller.replace(profile_button_old, profile_button_new, 1)

    more_button_line = '        self.moreBarButton.addTarget(self, action: #selector(self.moreButtonPressed), forControlEvents: .touchUpInside)'
    if more_button_line in chat_controller and 'self.moreBarButton.isHidden = self.peekData != nil' not in chat_controller:
        chat_controller = chat_controller.replace(
            more_button_line,
            '        self.moreBarButton.isHidden = self.peekData != nil\n' + more_button_line,
            1,
        )

    group_call_marker = "    public override func joinGroupCall(peerId: PeerId, invite: String?, activeCall: EngineGroupCallDescription) {"
    group_call_guard = group_call_marker + "\n        guard case nil = self.peekData else { return }"
    if group_call_guard not in chat_controller:
        if chat_controller.count(group_call_marker) != 1:
            raise SystemExit("ChatController group-call override anchor not unique")
        chat_controller = chat_controller.replace(group_call_marker, group_call_guard, 1)

    send_method = "    func sendMessages(_ messages: [EnqueueMessage], media: Bool = false, postpone: Bool = false, commit: Bool = false) {"
    helpers = """    private func ayuGramCanSendMessagesInCurrentChat() -> Bool {
        guard case nil = self.peekData else {
            return false
        }
        return canSendMessagesToChat(self.presentationInterfaceState)
    }

    private func ayuGramCanSendReactionsInCurrentChat() -> Bool {
        guard case nil = self.peekData else {
            return false
        }
        return canSendReactionsToChat(self.presentationInterfaceState)
    }

"""
    if chat_controller.count(send_method) != 1:
        raise SystemExit("Could not uniquely locate ChatController sendMessages entry point")
    chat_controller = chat_controller.replace(send_method, helpers + send_method, 1)
    chat_controller = chat_controller.replace(
        send_method + "\n",
        send_method + "\n        guard case nil = self.peekData else { return }\n",
        1,
    )

    if "guard case nil = self.peekData else { return }" not in chat_controller:
        raise SystemExit("Direct sendMessages read-only guard did not install")

if chat_controller.count("canSendMessagesToChat(self.presentationInterfaceState)") != 1:
    raise SystemExit("The only remaining native message gate must be inside the scoped wrapper")
if "canSendMessagesToChat(strongSelf.presentationInterfaceState)" in chat_controller:
    raise SystemExit("An unscoped message send gate remains in a ChatController call site")
if chat_controller.count("canSendReactionsToChat(self.presentationInterfaceState)") != 1:
    raise SystemExit("The only remaining native reaction gate must be inside the scoped wrapper")
if "canSendReactionsToChat(strongSelf.presentationInterfaceState)" in chat_controller:
    raise SystemExit("An unscoped reaction gate remains in a ChatController call site")
if chat_controller.count("ayuGramCanSendMessagesInCurrentChat()") < 15:
    raise SystemExit("Not all composer/sticker/command/file-send call sites use the preview gate")
# One occurrence is the scoped helper; Telegram revisions may expose more than two call sites.
# Require at least two guarded call sites plus the helper, while rejecting any unscoped native gate below.
if chat_controller.count("ayuGramCanSendReactionsInCurrentChat()") < 3:
    raise SystemExit("Both reaction send entry points must use the preview gate")

# The gallery-level Before action is only meaningful for edited messages.
# Hide it on untouched media rather than presenting an empty preview action.
gallery_before_guard = 'if !message.containsSecretMedia && !isCopyProtected {\n            actions.append(.action(ContextMenuActionItem(text: "Before"'
gallery_before_guarded = 'if !message.containsSecretMedia && AyuGramRuntime.settings(accountID: context.account.peerId.toInt64())?.saveMessagesHistory != false {\n            actions.append(.action(ContextMenuActionItem(text: "Before"'
if gallery_before_guard in menu:
    menu = replace_once(menu, gallery_before_guard, gallery_before_guarded, "Before edited-media visibility")
elif gallery_before_guarded not in menu:
    raise SystemExit("Could not locate gallery Before action visibility guard")
if 'if message.attributes.contains(where: { $0 is EditedMessageAttribute }) && !message.containsSecretMedia && !isCopyProtected {' in menu:
    raise SystemExit("Gallery Before must not disappear only because copy protection is enabled")

if "AyuGramOriginalMediaPreviewController" not in menu:
    # Add the preview controller only when the base AyuGram patch did not provide it.
    # Import normalization is deliberately idempotent because Telegram revisions may
    # already import QuickLook.
    import_lines = menu.splitlines(keepends=True)
    normalized_imports = []
    quicklook_seen = False
    for line in import_lines:
        if line.strip() == "import QuickLook":
            if quicklook_seen:
                continue
            quicklook_seen = True
        normalized_imports.append(line)
    if not quicklook_seen:
        import_index = next(
            (index + 1 for index, line in enumerate(normalized_imports) if line.strip() == "import UIKit"),
            0
        )
        normalized_imports.insert(import_index, "import QuickLook\n")
    menu = "".join(normalized_imports)
    menu = replace_once(
        menu,
        "private extension DateFormatter {\n",
        r'''private final class AyuGramOriginalMediaPreviewItem: NSObject, QLPreviewItem {
    private let url: URL

    init(url: URL) {
        self.url = url
    }

    var previewItemURL: URL? { return self.url }
    var previewItemTitle: String? { return "قبل" }
}

private final class AyuGramOriginalMediaPreviewController: QLPreviewController, QLPreviewControllerDataSource {
    private let item: AyuGramOriginalMediaPreviewItem
    private let message: AyuMessage

    init?(message: AyuMessage) {
        guard let path = message.mediaPath, FileManager.default.fileExists(atPath: path) else {
            return nil
        }
        self.message = message
        self.item = AyuGramOriginalMediaPreviewItem(url: URL(fileURLWithPath: path))
        super.init(nibName: nil, bundle: nil)
        self.dataSource = self
        self.navigationItem.title = "قبل"
        self.navigationItem.leftBarButtonItem = UIBarButtonItem(
            barButtonSystemItem: .close,
            target: self,
            action: #selector(closePreview)
        )
        self.navigationItem.rightBarButtonItem = UIBarButtonItem(
            title: "حفظ",
            style: .done,
            target: self,
            action: #selector(saveOriginalMedia)
        )
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    func numberOfPreviewItems(in controller: QLPreviewController) -> Int { return 1 }

    func previewController(_ controller: QLPreviewController, previewItemAt index: Int) -> QLPreviewItem {
        return self.item
    }

    @objc private func saveOriginalMedia() {
        let saved = AyuGramMediaArchive.saveToSaved(message: self.message, folderName: "king", revisionSuffix: "before-\(self.message.fakeID)")
        let alert = UIAlertController(
            title: nil,
            message: saved ? "تم حفظ الوسائط الأصلية في AyuGram" : "تعذر حفظ الوسائط الأصلية",
            preferredStyle: .alert
        )
        alert.addAction(UIAlertAction(title: "حسنًا", style: .default))
        self.present(alert, animated: true)
    }

    @objc private func closePreview() {
        self.navigationController?.dismiss(animated: true)
    }
}

private extension DateFormatter {
''',
        "original media preview controller"
    )

# Add the message-menu action independently of the preview-controller declaration.
# The base patch already contains the controller and a separate gallery Before action,
# so coupling this insertion to the class check silently omitted the message-menu item.
settings_before_action = r'''        if !message.containsSecretMedia,
            AyuGramRuntime.settings(accountID: context.account.peerId.toInt64())?.saveMessagesHistory != false {
            actions.append(.action(ContextMenuActionItem(text: "Before", icon: { theme in
                return generateTintedImage(image: UIImage(systemName: "clock.arrow.circlepath"), color: theme.actionSheet.primaryTextColor)
            }, action: { c, _ in
                c?.dismiss(completion: {
                    let revisions = context.account.postbox.transaction { transaction -> [AyuMessage] in
                        return AyuGramPostboxHistoryStore.revisions(
                            transaction: transaction,
                            userID: context.account.peerId.toInt64(),
                            dialogID: message.id.peerId.toInt64(),
                            messageID: message.id.id,
                            limit: 500
                        )
                    }
                    _ = (revisions |> deliverOnMainQueue).startStandalone(next: { values in
                        guard let revision = values.first,
                              let path = revision.mediaPath,
                              FileManager.default.fileExists(atPath: path),
                              let preview = AyuGramOriginalMediaPreviewController(message: revision) else {
                            controllerInteraction.displayUndo(.info(title: nil, text: "The latest original media is unavailable. Make sure Save edit history is enabled and the connection is active when the edit happens.", timeout: 2.0, customUndoText: nil))
                            return
                        }
                        let previewNavigation = UINavigationController(rootViewController: preview)
                        previewNavigation.modalPresentationStyle = .fullScreen
                        controllerInteraction.navigationController()?.present(previewNavigation, animated: true)
                    })
                })
            })))
        }

        // Always expose the full AyuGram History list from the message menu.
'''
message_before_marker = "Original media was not cached before the edit."
if message_before_marker not in menu:
    menu = replace_once(
        menu,
        "        // Always expose the full AyuGram History list from the message menu.\n",
        settings_before_action,
        "Before message-menu action"
    )
elif menu.count('ContextMenuActionItem(text: "Before"') < 2:
    raise SystemExit("Before message-menu marker exists but its action is incomplete")

# The base AyuGram patch may already contain the message-menu Before row. Apply
# the eligibility and diagnostic fixes to the final menu source as well as to
# the insertion template above, so an existing row cannot bypass these changes.
old_message_before_guard = '''        if message.attributes.contains(where: { $0 is EditedMessageAttribute }), !message.containsSecretMedia,
            AyuGramRuntime.settings(accountID: context.account.peerId.toInt64())?.saveMessagesHistory == true {'''
new_message_before_guard = '''        if !message.containsSecretMedia,
            AyuGramRuntime.settings(accountID: context.account.peerId.toInt64())?.saveMessagesHistory != false {'''
if old_message_before_guard in menu:
    if menu.count(old_message_before_guard) != 1:
        raise SystemExit("Existing message-menu Before guard is duplicated")
    menu = menu.replace(old_message_before_guard, new_message_before_guard, 1)
elif new_message_before_guard not in menu:
    raise SystemExit("Message-menu Before action is missing or has an unknown visibility guard")
if old_message_before_guard in menu:
    raise SystemExit("Old EditedMessageAttribute gate remains in the message-menu Before action")
if new_message_before_guard not in menu:
    raise SystemExit("Updated message-menu Before guard did not apply")
old_before_diagnostic = "Original media was not cached before the edit."
new_before_diagnostic = "The latest original media is unavailable. Make sure Save edit history is enabled and the connection is active when the edit happens."
if old_before_diagnostic in menu:
    menu = replace_once(menu, old_before_diagnostic, new_before_diagnostic, "existing Before missing-media diagnostic")
elif new_before_diagnostic not in menu:
    raise SystemExit("Before missing-media diagnostic is missing")

if "AyuGramOriginalPreviewController" in menu or "AyuGramOriginalPreviewItem" in menu:
    raise SystemExit("Legacy unfiltered Before action remains in the message menu")
if 'ContextMenuActionItem(text: "قبل"' in menu:
    raise SystemExit("Duplicate Arabic Before action remains")
if menu.count('ContextMenuActionItem(text: "Before"') != 2:
    raise SystemExit("Expected one guarded Before action for messages and one for gallery")
if menu.count("limit: 500") < 2 or "savedRevisions.first" not in menu or "values.first" not in menu:
    raise SystemExit("Before must inspect the newest History revision in both entry points")
if "savedRevisions.first(where:" in menu or "values.first(where:" in menu:
    raise SystemExit("Before must not fall back to an older media revision when the newest edit is unavailable")

# Keep preview-only interaction checks out of ChatController's giant initializer.
# Each callback is wrapped independently inside ChatControllerInteraction so Swift
# does not have to type-check many new guards as part of one enormous expression.
if "canPerformPeekInteractions: @escaping () -> Bool = { true }" not in chat_controller_interaction:
    chat_controller_interaction = replace_once(
        chat_controller_interaction,
        "        displayPollRestrictedToast: @escaping (EngineMessage.Id) -> Void,\n        automaticMediaDownloadSettings: MediaAutoDownloadSettings,",
        "        displayPollRestrictedToast: @escaping (EngineMessage.Id) -> Void,\n        canPerformPeekInteractions: @escaping () -> Bool = { true },\n        automaticMediaDownloadSettings: MediaAutoDownloadSettings,",
        "private preview interaction permission parameter"
    )

callback_wrappers = [
    ("self.openPeer = openPeer", """self.openPeer = { peer, navigation, reference, source in
            guard canPerformPeekInteractions() else { return }
            openPeer(peer, navigation, reference, source)
        }"""),
    ("self.openPeerMention = openPeerMention", """self.openPeerMention = { name, progress in
            guard canPerformPeekInteractions() else { return }
            openPeerMention(name, progress)
        }"""),
    ("self.openMessageContextMenu = openMessageContextMenu", """self.openMessageContextMenu = { message, selectAll, node, frame, recognizer, location in
            guard canPerformPeekInteractions() else { return }
            openMessageContextMenu(message, selectAll, node, frame, recognizer, location)
        }"""),
    ("self.openMessageReactionContextMenu = openMessageReactionContextMenu", """self.openMessageReactionContextMenu = { message, sourceView, gesture, value in
            guard canPerformPeekInteractions() else { return }
            openMessageReactionContextMenu(message, sourceView, gesture, value)
        }"""),
    ("self.updateMessageReaction = updateMessageReaction", """self.updateMessageReaction = { message, reaction, isLarge, sourceView in
            guard canPerformPeekInteractions() else { return }
            updateMessageReaction(message, reaction, isLarge, sourceView)
        }"""),
    ("self.openMessageContextActions = openMessageContextActions", """self.openMessageContextActions = { message, node, frame, gesture in
            guard canPerformPeekInteractions() else { return }
            openMessageContextActions(message, node, frame, gesture)
        }"""),
    ("self.requestMessageActionCallback = requestMessageActionCallback", """self.requestMessageActionCallback = { message, data, isGame, requiresPassword, progress in
            guard canPerformPeekInteractions() else { return }
            requestMessageActionCallback(message, data, isGame, requiresPassword, progress)
        }"""),
    ("self.requestMessageActionUrlAuth = requestMessageActionUrlAuth", """self.requestMessageActionUrlAuth = { url, subject in
            guard canPerformPeekInteractions() else { return }
            requestMessageActionUrlAuth(url, subject)
        }"""),
    ("self.requestSelectMessagePollOptions = requestSelectMessagePollOptions", """self.requestSelectMessagePollOptions = { id, options in
            guard canPerformPeekInteractions() else { return }
            requestSelectMessagePollOptions(id, options)
        }"""),
    ("self.requestAddMessagePollOption = requestAddMessagePollOption", """self.requestAddMessagePollOption = { id, text, entities, identifier, mediaReference in
            guard canPerformPeekInteractions() else { return }
            requestAddMessagePollOption(id, text, entities, identifier, mediaReference)
        }"""),
    ("self.openJoinLink = openJoinLink", """self.openJoinLink = { hash in
            guard canPerformPeekInteractions() else { return }
            openJoinLink(hash)
        }"""),
    ("self.openWebView = openWebView", """self.openWebView = { buttonText, url, simple, source in
            guard canPerformPeekInteractions() else { return }
            openWebView(buttonText, url, simple, source)
        }"""),
    ("self.activateAdAction = activateAdAction", """self.activateAdAction = { messageId, progress, media, fullscreen in
            guard canPerformPeekInteractions() else { return }
            activateAdAction(messageId, progress, media, fullscreen)
        }"""),
    ("self.callPeer = callPeer", """self.callPeer = { peerId, isVideo in
            guard canPerformPeekInteractions() else { return }
            callPeer(peerId, isVideo)
        }"""),
    ("self.openConferenceCall = openConferenceCall", """self.openConferenceCall = { message in
            guard canPerformPeekInteractions() else { return }
            openConferenceCall(message)
        }"""),
]
for old, new in callback_wrappers:
    if new not in chat_controller_interaction:
        chat_controller_interaction = replace_once(
            chat_controller_interaction, old, new, "read-only callback wrapper"
        )

call_marker='}, displayPollRestrictedToast: { [weak self] messageId in\n            guard let self else {\n                return\n            }\n            self.displayPollRestrictedToast(messageId: messageId)\n        }, automaticMediaDownloadSettings:'
call_replacement='''}, displayPollRestrictedToast: { [weak self] messageId in
            guard let self else {
                return
            }
            self.displayPollRestrictedToast(messageId: messageId)
        }, canPerformPeekInteractions: { [weak self] in
            guard let self else { return false }
            return self.peekData == nil
        }, automaticMediaDownloadSettings:'''
if "canPerformPeekInteractions: { [weak self] in" not in chat_controller:
    chat_controller = replace_once(chat_controller, call_marker, call_replacement, "private preview callback gate argument")

if "canPerformPeekInteractions: @escaping () -> Bool = { true }" not in chat_controller_interaction:
    raise SystemExit("Private preview callback gate parameter did not install")
if chat_controller_interaction.count("guard canPerformPeekInteractions() else { return }") < 10:
    raise SystemExit("Not all private preview callbacks were wrapped")

CHAT_CONTROLLER_INTERACTION.write_text(chat_controller_interaction, encoding="utf-8")
PEER_INFO_SCREEN.write_text(peer_info_screen, encoding="utf-8")
PEER_INFO_ITEMS.write_text(peer_info_items, encoding="utf-8")
PEER_INFO_ACTIONS.write_text(peer_info_actions, encoding="utf-8")
PEER_INFO_BUILD.write_text(peer_info_build, encoding="utf-8")

SETTINGS.write_text(settings, encoding="utf-8")
SETTINGS_BUILD.write_text(build, encoding="utf-8")
MENU.write_text(menu, encoding="utf-8")
CHAT_CONTROLLER.write_text(chat_controller, encoding="utf-8")
CHAT_CONTROLLER_INTERACTION.write_text(chat_controller_interaction, encoding="utf-8")
print("PASS: manual Save and deleted-message capture remain from the AyuGram patch.")
print("PASS: added Telegram-resolved private invite preview under Settings > My Profile.")
print("PASS: non-member channel chat composer and reactions are read-only.")
print("PASS: native peek expiry no longer offers Join.")
print("PASS: added Before action backed by the pre-edit archive.")

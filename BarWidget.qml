import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui

BarWidget {
  id: root
  moduleName: "goku-devil.zen-theme"
  implicitWidth: root.vertical ? root.barSize : button.implicitWidth
  implicitHeight: root.vertical ? Math.max(button.implicitHeight, Style.bar.iconSlot) : root.barSize

  readonly property string homeDir: Quickshell.env("HOME") || ""
  readonly property string syncScript: decodeURIComponent(Qt.resolvedUrl("sync.py").toString().replace(/^file:\/\//, ""))

  property bool popupOpen: false
  property bool busy: false
  property bool statusLoaded: false

  property string themeName: "default"
  property string themeMode: "dark"
  property int profileCount: 0
  property bool zenFound: true
  property bool inSync: false
  property bool restartNeeded: false
  property string lastError: ""

  property string corners: "rounded"
  property string fontFamily: ""
  property string omarchyFont: ""
  property bool fontMenuOpen: false
  property bool optionsOpen: false
  property bool fontsLoaded: false
  property bool fontsLoading: false
  property var installedFonts: []
  property string fontFilter: ""
  property bool autoSync: true
  property bool autoRestart: true
  property bool styleChrome: true
  property bool stylePages: true
  property bool styleWeb: true
  property bool styleHome: false
  property bool remoteFavicons: false
  property bool matchMode: true
  property bool syncAllProfiles: false

  property var palette: ({
    "background": "#282828",
    "darkBackground": "#1e1e1e",
    "lighterBackground": "#3c3836",
    "foreground": "#d4be98",
    "accent": "#7daea3",
    "red": "#ea6962",
    "yellow": "#d8a657",
    "green": "#a9b665",
    "blue": "#7daea3"
  })

  property var _queuedArgs: null

  Translations {
    id: strings
    directory: Qt.resolvedUrl("i18n")
  }

  function close() {
    popupOpen = false
    fontMenuOpen = false
    optionsOpen = false
    fontFilter = ""
  }

  // Neutralize markup-shaped dynamic text before passing it to Omarchy-owned
  // components (such as shared tooltips) whose Text.textFormat we do not own.
  function neutralizeMarkup(value) {
    return String(value || "")
      .replace(/[\x00-\x1f\x7f]/g, "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .slice(0, 120)
  }

  function safeHex(value, fallback) {
    var s = String(value || "")
    return /^#[0-9a-fA-F]{6}$/.test(s) ? s : fallback
  }

  function applyStatus(data) {
    if (!data || typeof data !== "object") return
    statusLoaded = true
    if (typeof data.themeName === "string") themeName = data.themeName
    if (data.themeMode === "light" || data.themeMode === "dark") themeMode = data.themeMode
    if (typeof data.profileCount === "number") profileCount = data.profileCount
    if (typeof data.zenFound === "boolean") zenFound = data.zenFound
    if (typeof data.inSync === "boolean") inSync = data.inSync
    if (typeof data.restartNeeded === "boolean") restartNeeded = data.restartNeeded
    if (typeof data.lastError === "string") lastError = data.lastError
    if (data.palette && typeof data.palette === "object") palette = data.palette
    if (data.config && typeof data.config === "object") {
      const cfg = data.config
      if (typeof cfg.corners === "string") corners = cfg.corners
      if (typeof cfg.fontFamily === "string") fontFamily = cfg.fontFamily
      if (typeof cfg.autoSync === "boolean") autoSync = cfg.autoSync
      if (typeof cfg.autoRestart === "boolean") autoRestart = cfg.autoRestart
      if (typeof cfg.styleChrome === "boolean") styleChrome = cfg.styleChrome
      if (typeof cfg.stylePages === "boolean") stylePages = cfg.stylePages
      if (typeof cfg.styleWeb === "boolean") styleWeb = cfg.styleWeb
      if (typeof cfg.styleHome === "boolean") styleHome = cfg.styleHome
      if (typeof cfg.remoteFavicons === "boolean") remoteFavicons = cfg.remoteFavicons
      if (typeof cfg.matchMode === "boolean") matchMode = cfg.matchMode
      if (typeof cfg.syncAllProfiles === "boolean") syncAllProfiles = cfg.syncAllProfiles
    }
    if (typeof data.omarchyFont === "string") omarchyFont = data.omarchyFont
  }

  function runCommand(args) {
    if (proc.running) {
      _queuedArgs = args
      return
    }
    busy = true
    proc.command = ["python3", root.syncScript].concat(args)
    proc.running = true
  }

  function refreshStatus() {
    runCommand(["status"])
  }

  function syncNow(notify) {
    runCommand(notify ? ["sync", "--notify"] : ["sync"])
  }

  function updateSetting(flag, value) {
    runCommand(["set", flag, value ? "true" : "false"])
  }

  function setCorners(name) {
    corners = name
    runCommand(["set", "--corners", name])
  }

  function setFontFamily(value) {
    fontFamily = value
    fontMenuOpen = false
    fontFilter = ""
    runCommand(["set", "--font", value])
  }

  function loadFontsIfNeeded() {
    if (fontsLoaded || fontsLoading || fontsProc.running) return
    fontsLoading = true
    fontsProc.command = ["python3", root.syncScript, "fonts"]
    fontsProc.running = true
  }

  readonly property string currentFontDisplay: {
    if (fontFamily === "") return strings.t("font.default")
    if (fontFamily === "@omarchy") {
      return omarchyFont !== ""
        ? strings.t("font.matchOmarchy").arg(omarchyFont)
        : strings.t("font.matchOmarchyPlain")
    }
    return fontFamily
  }

  readonly property string currentFontPreview: {
    if (fontFamily === "@omarchy") return omarchyFont !== "" ? omarchyFont : Style.font.family
    if (fontFamily !== "") return fontFamily
    return Style.font.family
  }

  readonly property var filteredFontItems: {
    var q = String(fontFilter || "").trim().toLowerCase()
    var matchLabel = root.omarchyFont !== ""
      ? strings.t("font.matchOmarchy").arg(root.omarchyFont)
      : strings.t("font.matchOmarchyPlain")
    var out = []
    var specials = [
      { value: "", label: strings.t("font.default"), previewFont: Style.font.family },
      { value: "@omarchy", label: matchLabel, previewFont: root.omarchyFont !== "" ? root.omarchyFont : Style.font.family }
    ]
    for (let s = 0; s < specials.length; s++) {
      if (q === "" || specials[s].label.toLowerCase().indexOf(q) !== -1) {
        out.push(specials[s])
      }
    }
    const list = root.installedFonts || []
    for (let i = 0; i < list.length; i++) {
      const name = String(list[i] || "")
      if (name === "") continue
      if (q === "" || name.toLowerCase().indexOf(q) !== -1) {
        out.push({ value: name, label: name, previewFont: name })
      }
    }
    return out
  }

  readonly property string tooltipTextRaw: {
    if (lastError !== "") return strings.t("tooltip.error")
    if (!zenFound) return strings.t("tooltip.missing")
    if (restartNeeded) return strings.t("tooltip.restart").arg(themeName)
    if (inSync) return strings.t("tooltip.synced").arg(themeName)
    return strings.t("tooltip.pending").arg(themeName)
  }

  readonly property color statusTint: {
    if (lastError !== "" || !zenFound) return Commons.Color.urgent
    if (restartNeeded) return Commons.Color.warning
    if (inSync) return Commons.Color.accent
    return Commons.Color.popups.text
  }

  Component.onCompleted: {
    refreshStatus()
  }

  Process {
    id: proc
    running: false
    stdout: StdioCollector {
      id: procOut
    }
    onExited: function(exitCode, exitStatus) {
      root.busy = false
      var raw = String(procOut.text || "").trim()
      if (raw !== "") {
        try {
          const parsed = JSON.parse(raw)
          root.applyStatus(parsed)
        } catch (e) {
          root.lastError = "Invalid sync output"
        }
      } else if (exitCode !== 0 && root.lastError === "") {
        root.lastError = "Sync helper exited with code " + String(exitCode)
      }
      if (root._queuedArgs !== null) {
        const nextArgs = root._queuedArgs
        root._queuedArgs = null
        root.runCommand(nextArgs)
      }
    }
  }

  Process {
    id: fontsProc
    running: false
    stdout: StdioCollector {
      id: fontsOut
    }
    onExited: function(exitCode, exitStatus) {
      root.fontsLoading = false
      var raw = String(fontsOut.text || "").trim()
      if (exitCode === 0 && raw !== "") {
        try {
          const parsed = JSON.parse(raw)
          if (parsed && Array.isArray(parsed.fonts)) {
            root.installedFonts = parsed.fonts
            root.fontsLoaded = true
          }
          if (parsed && typeof parsed.omarchyFont === "string") {
            root.omarchyFont = parsed.omarchyFont
          }
        } catch (e) {
          // Leave existing font list empty on parse error.
        }
      }
    }
  }

  // Watch Omarchy theme generation and our state file so the UI updates live
  // with zero idle polling timers.
  Commons.WatchedFile {
    id: themeGenWatcher
    path: root.homeDir + "/.local/state/omarchy/current/theme.generation"
    onTextChanged: if (root.statusLoaded) root.refreshStatus()
  }

  Commons.WatchedFile {
    id: statusWatcher
    path: root.homeDir + "/.local/state/omarchy/zen-theme/status.json"
    onTextChanged: {
      var raw = String(text || "").trim()
      if (raw === "") return
      try {
        root.applyStatus(JSON.parse(raw))
      } catch (e) {
        // Ignore partial or malformed external updates.
      }
    }
  }

  WidgetButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: "\u{F03D8}"
    fixedWidth: root.vertical ? root.barSize : -1
    fixedHeight: root.vertical ? Math.max(Style.bar.iconSlot, root.barSize) : -1
    active: root.lastError !== "" || !root.zenFound
    tooltipText: root.neutralizeMarkup(root.tooltipTextRaw)
    onPressed: function(mouseButton) {
      if (mouseButton === Qt.RightButton) {
        root.syncNow(true)
      } else {
        root.popupOpen = !root.popupOpen
        if (root.popupOpen) root.refreshStatus()
      }
    }
  }

  // Subtle warning dot when a Zen restart is pending after syncing.
  Rectangle {
    visible: root.restartNeeded && root.lastError === "" && root.zenFound
    width: Style.space(5)
    height: Style.space(5)
    radius: width / 2
    color: Commons.Color.warning
    anchors.right: root.vertical ? undefined : parent.right
    anchors.horizontalCenter: root.vertical ? parent.horizontalCenter : undefined
    anchors.horizontalCenterOffset: root.vertical ? Style.space(7) : 0
    anchors.top: root.fixedEdge === "end" ? undefined : parent.top
    anchors.bottom: root.fixedEdge === "end" ? parent.bottom : undefined
    anchors.rightMargin: Style.space(4)
    anchors.topMargin: root.vertical ? Style.space(4) : Style.space(5)
    anchors.bottomMargin: root.vertical ? Style.space(4) : Style.space(5)
  }

  PopupCard {
    id: popup
    anchorItem: root
    bar: root.bar
    owner: root
    open: root.popupOpen
    contentWidth: popup.fittedContentWidth(Style.space(316))
    contentHeight: popup.fittedContentHeight(body.implicitHeight)

    Column {
      id: body
      width: parent.width
      spacing: Style.space(8)

      // Compact header: icon, title + theme name, mode badge
      Row {
        width: parent.width
        spacing: Style.space(8)

        Text {
          textFormat: Text.PlainText
          text: "\u{F03D8}"
          color: root.safeHex(root.palette.accent, Commons.Color.accent)
          font.family: root.bar ? root.bar.fontFamily : Style.font.family
          font.pixelSize: Style.font.title
          anchors.verticalCenter: parent.verticalCenter
        }

        Column {
          width: parent.width - Style.space(86)
          spacing: Style.space(1)
          anchors.verticalCenter: parent.verticalCenter

          Text {
            width: parent.width
            textFormat: Text.PlainText
            elide: Text.ElideRight
            text: strings.t("title")
            color: Commons.Color.popups.text
            font.family: Style.font.family
            font.pixelSize: Style.font.subtitle
            font.bold: true
          }

          Text {
            width: parent.width
            textFormat: Text.PlainText
            elide: Text.ElideRight
            text: root.themeName
            color: Qt.darker(Commons.Color.popups.text, 1.35)
            font.family: Style.font.family
            font.pixelSize: Style.font.caption
          }
        }

        Rectangle {
          anchors.verticalCenter: parent.verticalCenter
          radius: Style.cornerRadius > 0 ? Math.min(Style.cornerRadius, Style.space(6)) : 0
          color: Style.normalFillFor(Commons.Color.popups.text, Commons.Color.accent)
          border.width: 1
          border.color: Style.normalBorderFor(Commons.Color.popups.text, Commons.Color.accent)
          implicitWidth: modeLabel.implicitWidth + Style.space(10)
          implicitHeight: modeLabel.implicitHeight + Style.space(4)

          Text {
            id: modeLabel
            anchors.centerIn: parent
            textFormat: Text.PlainText
            text: root.themeMode === "light" ? strings.t("mode.light") : strings.t("mode.dark")
            color: Commons.Color.popups.text
            font.family: Style.font.family
            font.pixelSize: Style.font.caption
          }
        }
      }

      // Slim palette swatch bar
      Row {
        width: parent.width
        spacing: Style.space(3)

        Repeater {
          model: [
            root.safeHex(root.palette.darkBackground, "#1e1e1e"),
            root.safeHex(root.palette.background, "#282828"),
            root.safeHex(root.palette.lighterBackground, "#3c3836"),
            root.safeHex(root.palette.foreground, "#d4be98"),
            root.safeHex(root.palette.accent, "#7daea3"),
            root.safeHex(root.palette.red, "#ea6962"),
            root.safeHex(root.palette.yellow, "#d8a657"),
            root.safeHex(root.palette.green, "#a9b665")
          ]

          Rectangle {
            width: Math.max(8, (body.width - Style.space(3) * 7) / 8)
            height: Style.space(5)
            radius: Style.cornerRadius > 0 ? Math.min(Style.cornerRadius, Style.space(2)) : 0
            color: modelData
          }
        }
      }

      // Show only error or missing-profile notices
      Rectangle {
        visible: root.lastError !== "" || !root.zenFound
        width: parent.width
        radius: Style.cornerRadius > 0 ? Math.min(Style.cornerRadius, Style.space(6)) : 0
        color: Style.normalFillFor(Commons.Color.popups.text, Commons.Color.accent)
        border.width: 1
        border.color: Util.alpha(root.statusTint, 0.45)
        implicitHeight: noticeText.implicitHeight + Style.space(10)

        Text {
          id: noticeText
          anchors.left: parent.left
          anchors.right: parent.right
          anchors.verticalCenter: parent.verticalCenter
          anchors.margins: Style.space(7)
          textFormat: Text.PlainText
          wrapMode: Text.WordWrap
          text: root.lastError !== ""
            ? strings.t("status.error").arg(root.lastError)
            : strings.t("status.missing")
          color: root.statusTint
          font.family: Style.font.family
          font.pixelSize: Style.font.caption
          font.bold: true
        }
      }

      // Rounded corners selector
      Column {
        width: parent.width
        spacing: Style.space(5)

        Text {
          textFormat: Text.PlainText
          text: strings.t("section.corners")
          color: Qt.darker(Commons.Color.popups.text, 1.35)
          font.family: Style.font.family
          font.pixelSize: Style.font.caption
          font.bold: true
        }

        Row {
          width: parent.width
          spacing: Style.space(4)

          Repeater {
            model: [
              { id: "sharp", label: strings.t("corners.sharp") },
              { id: "subtle", label: strings.t("corners.subtle") },
              { id: "rounded", label: strings.t("corners.rounded") },
              { id: "pill", label: strings.t("corners.pill") }
            ]

            Button {
              width: (body.width - Style.space(4) * 3) / 4
              horizontalPadding: Style.space(4)
              text: modelData.label
              bordered: true
              selected: root.corners === modelData.id
              foreground: Commons.Color.popups.text
              accent: Commons.Color.accent
              onClicked: if (!root.busy && root.corners !== modelData.id) root.setCorners(modelData.id)
            }
          }
        }
      }

      // Font menu (inline expandable picker)
      Column {
        width: parent.width
        spacing: Style.space(5)

        Text {
          textFormat: Text.PlainText
          text: strings.t("section.font")
          color: Qt.darker(Commons.Color.popups.text, 1.35)
          font.family: Style.font.family
          font.pixelSize: Style.font.caption
          font.bold: true
        }

        Button {
          id: fontTrigger
          width: parent.width
          bordered: true
          leftAlign: true
          text: root.currentFontDisplay + (root.fontMenuOpen ? "  ▴" : "  ▾")
          fontFamily: root.currentFontPreview
          foreground: Commons.Color.popups.text
          accent: Commons.Color.accent
          selected: root.fontMenuOpen
          onClicked: {
            root.fontMenuOpen = !root.fontMenuOpen
            if (root.fontMenuOpen) {
              root.optionsOpen = false
              root.loadFontsIfNeeded()
              Qt.callLater(function() { fontSearch.forceActiveFocus() })
            } else {
              root.fontFilter = ""
              fontSearch.text = ""
            }
          }
        }

        BorderSurface {
          id: fontDrawer
          visible: root.fontMenuOpen
          width: parent.width
          implicitHeight: root.fontMenuOpen ? fontDrawerCol.implicitHeight + Style.space(12) : 0
          radius: Style.cornerRadius
          color: Style.normalFillFor(Commons.Color.popups.text, Commons.Color.accent)
          borderSpec: Border.controlSpec("normal", Commons.Color.popups.text, Commons.Color.accent)

          opacity: root.fontMenuOpen ? 1 : 0
          Behavior on opacity {
            NumberAnimation { duration: Style.duration(160); easing.type: Easing.OutCubic }
          }

          Column {
            id: fontDrawerCol
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.margins: Style.space(6)
            spacing: Style.space(6)

            TextField {
              id: fontSearch
              width: parent.width
              placeholderText: strings.t("font.search")
              foreground: Commons.Color.popups.text
              accent: Commons.Color.accent
              font.family: Style.font.family
              font.pixelSize: Style.font.body
              onTextChanged: root.fontFilter = text
            }

            Text {
              visible: root.fontsLoading
              width: parent.width
              textFormat: Text.PlainText
              horizontalAlignment: Text.AlignHCenter
              text: strings.t("font.loading")
              color: Qt.darker(Commons.Color.popups.text, 1.35)
              font.family: Style.font.family
              font.pixelSize: Style.font.caption
            }

            Text {
              visible: !root.fontsLoading && root.filteredFontItems.length === 0
              width: parent.width
              textFormat: Text.PlainText
              horizontalAlignment: Text.AlignHCenter
              text: strings.t("font.noMatches")
              color: Qt.darker(Commons.Color.popups.text, 1.35)
              font.family: Style.font.family
              font.pixelSize: Style.font.caption
            }

            ListView {
              id: fontList
              visible: root.filteredFontItems.length > 0
              width: parent.width
              height: Math.min(Style.space(160), Math.max(Style.space(28), root.filteredFontItems.length * Style.space(26)))
              clip: true
              model: root.filteredFontItems
              boundsBehavior: Flickable.StopAtBounds
              spacing: Style.space(2)

              delegate: Rectangle {
                required property var modelData
                width: fontList.width
                height: Style.space(24)
                radius: Style.cornerRadius > 0 ? Math.min(Style.cornerRadius, Style.space(5)) : 0
                readonly property bool isCurrent: root.fontFamily === modelData.value
                color: isCurrent
                  ? Style.selectedFillFor(Commons.Color.popups.text, Commons.Color.accent)
                  : (fontRowMouse.containsMouse
                      ? Style.hoverFillFor(Commons.Color.popups.text, Commons.Color.accent)
                      : "transparent")

                Text {
                  anchors.left: parent.left
                  anchors.right: parent.right
                  anchors.verticalCenter: parent.verticalCenter
                  anchors.leftMargin: Style.space(8)
                  anchors.rightMargin: Style.space(8)
                  textFormat: Text.PlainText
                  elide: Text.ElideRight
                  text: (parent.isCurrent ? "●  " : "") + modelData.label
                  color: parent.isCurrent ? Commons.Color.accent : Commons.Color.popups.text
                  font.family: modelData.previewFont
                  font.pixelSize: Style.font.body
                }

                MouseArea {
                  id: fontRowMouse
                  anchors.fill: parent
                  hoverEnabled: true
                  cursorShape: Qt.PointingHandCursor
                  onClicked: {
                    fontSearch.text = ""
                    root.setFontFamily(modelData.value)
                  }
                }
              }
            }
          }
        }
      }

      // Collapsible options drawer — keeps every setting accessible without clutter
      Button {
        width: parent.width
        bordered: true
        leftAlign: true
        text: strings.t("section.scope") + (root.optionsOpen ? "  ▴" : "  ▾")
        foreground: Commons.Color.popups.text
        accent: Commons.Color.accent
        selected: root.optionsOpen
        onClicked: {
          root.optionsOpen = !root.optionsOpen
          if (root.optionsOpen) root.fontMenuOpen = false
        }
      }

      BorderSurface {
        visible: root.optionsOpen
        width: parent.width
        implicitHeight: root.optionsOpen ? optionsCol.implicitHeight + Style.space(12) : 0
        radius: Style.cornerRadius
        color: Style.normalFillFor(Commons.Color.popups.text, Commons.Color.accent)
        borderSpec: Border.controlSpec("normal", Commons.Color.popups.text, Commons.Color.accent)

        opacity: root.optionsOpen ? 1 : 0
        Behavior on opacity {
          NumberAnimation { duration: Style.duration(160); easing.type: Easing.OutCubic }
        }

        Column {
          id: optionsCol
          anchors.left: parent.left
          anchors.right: parent.right
          anchors.top: parent.top
          anchors.margins: Style.space(8)
          spacing: Style.space(6)

          Row {
            width: parent.width
            spacing: Style.space(8)

            Text {
              width: parent.width - swAuto.implicitWidth - Style.space(8)
              textFormat: Text.PlainText
              elide: Text.ElideRight
              text: strings.t("opt.autoSync")
              color: Commons.Color.popups.text
              font.family: Style.font.family
              font.pixelSize: Style.font.body
              anchors.verticalCenter: parent.verticalCenter
            }
            ToggleSwitch {
              id: swAuto
              trackHeight: Style.space(18)
              checked: root.autoSync
              busy: root.busy
              foreground: Commons.Color.popups.text
              accent: Commons.Color.accent
              onToggled: {
                root.autoSync = !root.autoSync
                root.updateSetting("--auto-sync", root.autoSync)
              }
            }
          }

          Row {
            width: parent.width
            spacing: Style.space(8)

            Text {
              width: parent.width - swRestart.implicitWidth - Style.space(8)
              textFormat: Text.PlainText
              elide: Text.ElideRight
              text: strings.t("opt.autoRestart")
              color: Commons.Color.popups.text
              font.family: Style.font.family
              font.pixelSize: Style.font.body
              anchors.verticalCenter: parent.verticalCenter
            }
            ToggleSwitch {
              id: swRestart
              trackHeight: Style.space(18)
              checked: root.autoRestart
              busy: root.busy
              foreground: Commons.Color.popups.text
              accent: Commons.Color.accent
              onToggled: {
                root.autoRestart = !root.autoRestart
                root.updateSetting("--auto-restart", root.autoRestart)
              }
            }
          }

          Row {
            width: parent.width
            spacing: Style.space(8)

            Text {
              width: parent.width - swChrome.implicitWidth - Style.space(8)
              textFormat: Text.PlainText
              elide: Text.ElideRight
              text: strings.t("opt.chrome")
              color: Commons.Color.popups.text
              font.family: Style.font.family
              font.pixelSize: Style.font.body
              anchors.verticalCenter: parent.verticalCenter
            }
            ToggleSwitch {
              id: swChrome
              trackHeight: Style.space(18)
              checked: root.styleChrome
              busy: root.busy
              foreground: Commons.Color.popups.text
              accent: Commons.Color.accent
              onToggled: {
                root.styleChrome = !root.styleChrome
                root.updateSetting("--style-chrome", root.styleChrome)
              }
            }
          }

          Row {
            width: parent.width
            spacing: Style.space(8)

            Text {
              width: parent.width - swPages.implicitWidth - Style.space(8)
              textFormat: Text.PlainText
              elide: Text.ElideRight
              text: strings.t("opt.pages")
              color: Commons.Color.popups.text
              font.family: Style.font.family
              font.pixelSize: Style.font.body
              anchors.verticalCenter: parent.verticalCenter
            }
            ToggleSwitch {
              id: swPages
              trackHeight: Style.space(18)
              checked: root.stylePages
              busy: root.busy
              foreground: Commons.Color.popups.text
              accent: Commons.Color.accent
              onToggled: {
                root.stylePages = !root.stylePages
                root.updateSetting("--style-pages", root.stylePages)
              }
            }
          }

          Row {
            width: parent.width
            spacing: Style.space(8)

            Text {
              width: parent.width - swHome.implicitWidth - Style.space(8)
              textFormat: Text.PlainText
              elide: Text.ElideRight
              text: strings.t("opt.home")
              color: Commons.Color.popups.text
              font.family: Style.font.family
              font.pixelSize: Style.font.body
              anchors.verticalCenter: parent.verticalCenter
            }
            ToggleSwitch {
              id: swHome
              trackHeight: Style.space(18)
              checked: root.styleHome
              busy: root.busy
              foreground: Commons.Color.popups.text
              accent: Commons.Color.accent
              onToggled: {
                root.styleHome = !root.styleHome
                root.updateSetting("--style-home", root.styleHome)
              }
            }
          }

          Row {
            visible: root.styleHome
            width: parent.width
            spacing: Style.space(8)

            Text {
              width: parent.width - swRemoteFav.implicitWidth - Style.space(8)
              textFormat: Text.PlainText
              elide: Text.ElideRight
              text: strings.t("opt.remoteFavicons")
              color: Commons.Color.popups.text
              font.family: Style.font.family
              font.pixelSize: Style.font.body
              anchors.verticalCenter: parent.verticalCenter
            }
            ToggleSwitch {
              id: swRemoteFav
              trackHeight: Style.space(18)
              checked: root.remoteFavicons
              busy: root.busy
              foreground: Commons.Color.popups.text
              accent: Commons.Color.accent
              onToggled: {
                root.remoteFavicons = !root.remoteFavicons
                root.updateSetting("--remote-favicons", root.remoteFavicons)
              }
            }
          }

          Row {
            width: parent.width
            spacing: Style.space(8)

            Text {
              width: parent.width - swWeb.implicitWidth - Style.space(8)
              textFormat: Text.PlainText
              elide: Text.ElideRight
              text: strings.t("opt.web")
              color: Commons.Color.popups.text
              font.family: Style.font.family
              font.pixelSize: Style.font.body
              anchors.verticalCenter: parent.verticalCenter
            }
            ToggleSwitch {
              id: swWeb
              trackHeight: Style.space(18)
              checked: root.styleWeb
              busy: root.busy
              foreground: Commons.Color.popups.text
              accent: Commons.Color.accent
              onToggled: {
                root.styleWeb = !root.styleWeb
                root.updateSetting("--style-web", root.styleWeb)
              }
            }
          }

          Row {
            width: parent.width
            spacing: Style.space(8)

            Text {
              width: parent.width - swMode.implicitWidth - Style.space(8)
              textFormat: Text.PlainText
              elide: Text.ElideRight
              text: strings.t("opt.matchMode")
              color: Commons.Color.popups.text
              font.family: Style.font.family
              font.pixelSize: Style.font.body
              anchors.verticalCenter: parent.verticalCenter
            }
            ToggleSwitch {
              id: swMode
              trackHeight: Style.space(18)
              checked: root.matchMode
              busy: root.busy
              foreground: Commons.Color.popups.text
              accent: Commons.Color.accent
              onToggled: {
                root.matchMode = !root.matchMode
                root.updateSetting("--match-mode", root.matchMode)
              }
            }
          }

          Row {
            visible: root.profileCount > 1
            width: parent.width
            spacing: Style.space(8)

            Text {
              width: parent.width - swAll.implicitWidth - Style.space(8)
              textFormat: Text.PlainText
              elide: Text.ElideRight
              text: strings.t("opt.allProfiles")
              color: Commons.Color.popups.text
              font.family: Style.font.family
              font.pixelSize: Style.font.body
              anchors.verticalCenter: parent.verticalCenter
            }
            ToggleSwitch {
              id: swAll
              trackHeight: Style.space(18)
              checked: root.syncAllProfiles
              busy: root.busy
              foreground: Commons.Color.popups.text
              accent: Commons.Color.accent
              onToggled: {
                root.syncAllProfiles = !root.syncAllProfiles
                root.updateSetting("--sync-all", root.syncAllProfiles)
              }
            }
          }
        }
      }
    }
  }
}

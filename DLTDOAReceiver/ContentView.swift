import SwiftUI

enum LogFilter: String, CaseIterable, Identifiable {
    case all = "All"
    case packets = "PKT"
    case errors = "ERR"

    var id: String { rawValue }
}

struct ContentView: View {
    @StateObject private var manager = DLTDOAManager()

    // Map UI controls
    @State private var showDimensions = true
    @State private var showTrail = true
    @State private var focusOnBases = false
    @State private var isFullscreenMap = false
    @State private var useSmoothedPosition = true

    // Sheets
    @State private var showSettingsSheet = false
    @State private var showLogsSheet = false
    @State private var showImport = false
    @State private var showReport = false
    @State private var importedText = ""
    @State private var importedSummary = ""
    @State private var exportText = ""
    @State private var logFilter: LogFilter = .all

    private var activePosition: SolvedPosition? {
        useSmoothedPosition ? (manager.smoothedPosition ?? manager.solvedPosition) : manager.solvedPosition
    }

    private var sortedAnchors: [AnchorObservation] {
        manager.observationsByAddress.values.sorted { $0.address < $1.address }
    }

    private var filteredLogs: [LogEntry] {
        switch logFilter {
        case .all:
            return manager.logs
        case .packets:
            return manager.logs.filter { $0.level == .packet }
        case .errors:
            return manager.logs.filter { $0.level == .error || $0.level == .warning }
        }
    }

    private var statusAccentColor: Color {
        if activePosition != nil {
            return Color(hex: 0x10B981) // Emerald
        } else if manager.isRunning {
            return Color(hex: 0xF59E0B) // Amber (scanning)
        } else {
            return Color(hex: 0x94A3B8) // Slate
        }
    }

    private var statusBadgeTitle: String {
        if activePosition != nil {
            return "LIVE"
        } else if manager.isRunning {
            return "SCANNING"
        } else {
            return manager.lifecycleState.uppercased()
        }
    }

    var body: some View {
        ZStack {
            // Full-bleed Architectural Floorplan Map
            FloorplanMapView(
                observations: sortedAnchors,
                solvedPosition: activePosition,
                positionTrail: manager.positionTrail,
                showDimensions: showDimensions,
                showTrail: showTrail,
                focusOnBases: focusOnBases
            )
            .ignoresSafeArea(edges: .top)

            // Floating HUD + Bottom Telemetry Deck
            VStack(spacing: 0) {
                topHudBar
                    .padding(.horizontal, 14)
                    .padding(.top, 8)

                Spacer()

                HStack {
                    Spacer()
                    mapControlPill
                        .padding(.trailing, 14)
                        .padding(.bottom, 12)
                }

                if !isFullscreenMap {
                    bottomTelemetryDeck
                        .padding(.horizontal, 12)
                        .padding(.bottom, 10)
                        .transition(.move(edge: .bottom).combined(with: .opacity))
                }
            }
        }
        .animation(.spring(response: 0.35, dampingFraction: 0.86), value: isFullscreenMap)
        .onDisappear { manager.stopSession() }
        .sheet(isPresented: $showSettingsSheet) {
            settingsSheet
        }
        .sheet(isPresented: $showLogsSheet) {
            diagnosticsAndLogsSheet
        }
        .sheet(isPresented: $showImport) {
            importLogSheet
        }
        .sheet(isPresented: $showReport) {
            reportExportSheet
        }
    }

    // MARK: - Top Floating Glass HUD

    private var topHudBar: some View {
        HStack(spacing: 8) {
            // Live status pill
            HStack(spacing: 8) {
                ZStack {
                    Circle()
                        .fill(statusAccentColor.opacity(0.28))
                        .frame(width: 16, height: 16)
                    Circle()
                        .fill(statusAccentColor)
                        .frame(width: 8, height: 8)
                }

                VStack(alignment: .leading, spacing: 1) {
                    HStack(spacing: 6) {
                        Text("UWB DL-TDoA")
                            .font(.system(size: 13, weight: .bold, design: .rounded))
                            .foregroundStyle(Color(hex: 0x0F172A))
                        Text(statusBadgeTitle)
                            .font(.system(size: 9.5, weight: .heavy, design: .monospaced))
                            .foregroundStyle(statusAccentColor)
                            .padding(.horizontal, 6)
                            .padding(.vertical, 2)
                            .background(statusAccentColor.opacity(0.14), in: Capsule())
                    }

                    HStack(spacing: 6) {
                        Text("\(sortedAnchors.count) base")
                        Text("•")
                        if manager.updateRateHz > 0.1 {
                            Text(String(format: "%.1f Hz", manager.updateRateHz))
                        } else {
                            Text("ID \(manager.networkIdentifierText)")
                        }
                    }
                    .font(.system(size: 10.5, weight: .medium, design: .monospaced))
                    .foregroundStyle(Color(hex: 0x475569))
                }
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            .background(.ultraThinMaterial, in: Capsule())
            .overlay(Capsule().stroke(Color.white.opacity(0.65), lineWidth: 1))
            .shadow(color: Color.black.opacity(0.08), radius: 10, x: 0, y: 4)

            Spacer()

            // Quick toolbar buttons
            HStack(spacing: 6) {
                hudIconButton(systemName: "slider.horizontal.3", tint: Color(hex: 0x0F172A)) {
                    showSettingsSheet = true
                }
                hudIconButton(systemName: "terminal", tint: Color(hex: 0x0F172A)) {
                    showLogsSheet = true
                }
            }
        }
    }

    private func hudIconButton(systemName: String, tint: Color, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: systemName)
                .font(.system(size: 15, weight: .semibold))
                .foregroundStyle(tint)
                .frame(width: 40, height: 40)
                .background(.ultraThinMaterial, in: Circle())
                .overlay(Circle().stroke(Color.white.opacity(0.65), lineWidth: 1))
                .shadow(color: Color.black.opacity(0.08), radius: 8, x: 0, y: 3)
        }
    }

    // MARK: - Right-Side Floating Map Controls

    private var mapControlPill: some View {
        VStack(spacing: 2) {
            mapToolButton(
                systemName: focusOnBases ? "arrow.down.right.and.arrow.up.left" : "viewfinder",
                isActive: focusOnBases,
                label: "Zoom Bases"
            ) {
                focusOnBases.toggle()
            }
            Divider().frame(width: 24)
            mapToolButton(
                systemName: "ruler",
                isActive: showDimensions,
                label: "Dimensions"
            ) {
                showDimensions.toggle()
            }
            Divider().frame(width: 24)
            mapToolButton(
                systemName: "point.topleft.down.to.point.bottomright.curvepath",
                isActive: showTrail,
                label: "Trail"
            ) {
                showTrail.toggle()
            }
            if !manager.positionTrail.isEmpty {
                Divider().frame(width: 24)
                mapToolButton(systemName: "eraser", isActive: false, label: "Clear Trail") {
                    manager.clearTrail()
                }
            }
            Divider().frame(width: 24)
            mapToolButton(
                systemName: isFullscreenMap ? "rectangle.compress.vertical" : "rectangle.expand.vertical",
                isActive: isFullscreenMap,
                label: "Fullscreen"
            ) {
                isFullscreenMap.toggle()
            }
        }
        .padding(.vertical, 4)
        .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .stroke(Color.white.opacity(0.65), lineWidth: 1)
        )
        .shadow(color: Color.black.opacity(0.10), radius: 10, x: 0, y: 4)
    }

    private func mapToolButton(
        systemName: String,
        isActive: Bool,
        label: String,
        action: @escaping () -> Void
    ) -> some View {
        Button(action: action) {
            Image(systemName: systemName)
                .font(.system(size: 14, weight: .semibold))
                .foregroundStyle(isActive ? Color(hex: 0x0A84FF) : Color(hex: 0x334155))
                .frame(width: 38, height: 34)
        }
        .accessibilityLabel(label)
    }

    // MARK: - Bottom Glass Telemetry & Control Deck

    private var bottomTelemetryDeck: some View {
        VStack(spacing: 12) {
            // Permission / compatibility banner only when needed
            if !manager.isSupported || !manager.isAuthorizedForLocation {
                permissionBanner
            }

            // 1. Live Position Readout
            positionTelemetryHeader

            // 2. Active Bases Strip
            anchorStrip

            // 3. Action Controls
            actionBar
        }
        .padding(14)
        .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 24, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 24, style: .continuous)
                .stroke(Color.white.opacity(0.75), lineWidth: 1.1)
        )
        .shadow(color: Color.black.opacity(0.14), radius: 20, x: 0, y: 8)
    }

    private var permissionBanner: some View {
        HStack(spacing: 10) {
            Image(systemName: "exclamationmark.triangle.fill")
                .foregroundStyle(.orange)
            Text(!manager.isSupported ? manager.supportReason : "Cần cấp quyền Vị trí (When In Use) để chạy UWB DL-TDoA.")
                .font(.caption)
                .foregroundStyle(Color(hex: 0x0F172A))
                .lineLimit(2)
            Spacer()
            if manager.isSupported && !manager.isAuthorizedForLocation {
                Button("Cấp quyền") {
                    manager.requestLocationPermission()
                }
                .font(.caption.bold())
                .buttonStyle(.borderedProminent)
                .controlSize(.mini)
            }
        }
        .padding(10)
        .background(Color.orange.opacity(0.12), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
    }

    private var positionTelemetryHeader: some View {
        HStack(spacing: 10) {
            if let pos = activePosition {
                coordTile(title: "X", meters: pos.x, accent: Color(hex: 0x0A84FF))
                coordTile(title: "Y", meters: pos.y, accent: Color(hex: 0x4F46E5))
                rmsTile(residual: pos.residualMeters)
            } else {
                HStack(spacing: 10) {
                    if manager.isRunning {
                        ProgressView()
                            .controlSize(.small)
                    } else {
                        Image(systemName: "location.viewfinder")
                            .font(.title3)
                            .foregroundStyle(Color(hex: 0x64748B))
                    }
                    VStack(alignment: .leading, spacing: 2) {
                        Text(manager.isRunning ? "Đang chờ tín hiệu từ ≥ 3 Base..." : "Sẵn sàng định vị UWB")
                            .font(.system(size: 13.5, weight: .semibold, design: .rounded))
                            .foregroundStyle(Color(hex: 0x0F172A))
                        Text(manager.statusMessage)
                            .font(.system(size: 11, design: .rounded))
                            .foregroundStyle(Color(hex: 0x64748B))
                            .lineLimit(1)
                    }
                    Spacer()
                }
                .padding(.vertical, 6)
                .padding(.horizontal, 10)
                .background(Color.white.opacity(0.55), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
            }
        }
    }

    private func coordTile(title: String, meters: Double, accent: Color) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack(spacing: 4) {
                Text(title)
                    .font(.system(size: 10, weight: .heavy, design: .rounded))
                    .foregroundStyle(accent)
                Spacer()
                Text(String(format: "%.0f cm", meters * 100.0))
                    .font(.system(size: 10, weight: .medium, design: .monospaced))
                    .foregroundStyle(Color(hex: 0x64748B))
            }
            Text(String(format: "%.2f m", meters))
                .font(.system(size: 20, weight: .bold, design: .rounded).monospacedDigit())
                .foregroundStyle(Color(hex: 0x0F172A))
        }
        .padding(.horizontal, 11)
        .padding(.vertical, 8)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.white.opacity(0.72), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
    }

    private func rmsTile(residual: Double) -> some View {
        let qualityColor: Color = residual < 0.30
            ? Color(hex: 0x10B981)
            : (residual < 0.80 ? Color(hex: 0xF59E0B) : Color(hex: 0xEF4444))
        return VStack(alignment: .leading, spacing: 2) {
            Text("RMS")
                .font(.system(size: 10, weight: .heavy, design: .rounded))
                .foregroundStyle(qualityColor)
            Text(String(format: "±%.2f", residual))
                .font(.system(size: 17, weight: .bold, design: .rounded).monospacedDigit())
                .foregroundStyle(qualityColor)
            Text("meters")
                .font(.system(size: 9, weight: .medium, design: .rounded))
                .foregroundStyle(Color(hex: 0x64748B))
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 7)
        .background(qualityColor.opacity(0.11), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
    }

    private var anchorStrip: some View {
        let now = Date()
        return ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                if sortedAnchors.isEmpty {
                    ForEach([0xA1A1, 0xA3A3, 0xA4A4], id: \.self) { addr in
                        let info = AnchorVisualInfo.forAddress(addr)
                        HStack(spacing: 7) {
                            Circle()
                                .strokeBorder(info.color.opacity(0.6), lineWidth: 2)
                                .frame(width: 10, height: 10)
                            VStack(alignment: .leading, spacing: 1) {
                                Text(info.label)
                                    .font(.system(size: 11.5, weight: .bold, design: .rounded))
                                    .foregroundStyle(Color(hex: 0x334155))
                                Text("Chờ tín hiệu")
                                    .font(.system(size: 9.5, design: .monospaced))
                                    .foregroundStyle(Color(hex: 0x94A3B8))
                            }
                        }
                        .padding(.horizontal, 10)
                        .padding(.vertical, 7)
                        .background(Color.white.opacity(0.45), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                    }
                } else {
                    ForEach(sortedAnchors) { obs in
                        let info = AnchorVisualInfo.forAddress(obs.address)
                        let fresh = now.timeIntervalSince(obs.updatedAt) <= 2.5
                        HStack(spacing: 7) {
                            Circle()
                                .fill(fresh ? info.color : Color.gray.opacity(0.4))
                                .frame(width: 9, height: 9)
                            VStack(alignment: .leading, spacing: 1) {
                                HStack(spacing: 4) {
                                    Text(info.label)
                                        .font(.system(size: 11.5, weight: .bold, design: .rounded))
                                        .foregroundStyle(Color(hex: 0x0F172A))
                                    Text(String(format: "%.0f dBm", obs.signalStrength))
                                        .font(.system(size: 9.5, weight: .semibold, design: .monospaced))
                                        .foregroundStyle(obs.signalStrength > -75 ? Color(hex: 0x059669) : Color(hex: 0xD97706))
                                }
                                Text(String(format: "(%.2f, %.2f) m", obs.position3D.x, obs.position3D.y))
                                    .font(.system(size: 9.5, weight: .medium, design: .monospaced))
                                    .foregroundStyle(Color(hex: 0x475569))
                            }
                        }
                        .padding(.horizontal, 10)
                        .padding(.vertical, 7)
                        .background(Color.white.opacity(fresh ? 0.80 : 0.42), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                        .overlay(
                            RoundedRectangle(cornerRadius: 12, style: .continuous)
                                .stroke(info.color.opacity(fresh ? 0.35 : 0.12), lineWidth: 1)
                        )
                    }
                }
            }
        }
    }

    private var actionBar: some View {
        HStack(spacing: 10) {
            // Primary Start / Stop Button
            Button {
                if manager.sessionRequested {
                    manager.stopSession()
                } else {
                    manager.startSession()
                }
            } label: {
                HStack(spacing: 8) {
                    Image(systemName: manager.sessionRequested ? "stop.fill" : "play.fill")
                        .font(.system(size: 14, weight: .bold))
                    Text(manager.sessionRequested ? "Dừng đo" : "Bắt đầu định vị")
                        .font(.system(size: 15, weight: .bold, design: .rounded))
                }
                .foregroundStyle(.white)
                .frame(maxWidth: .infinity)
                .frame(height: 46)
                .background(
                    LinearGradient(
                        colors: manager.sessionRequested
                            ? [Color(hex: 0xEF4444), Color(hex: 0xDC2626)]
                            : [Color(hex: 0x0A84FF), Color(hex: 0x4F46E5)],
                        startPoint: .leading,
                        endPoint: .trailing
                    ),
                    in: RoundedRectangle(cornerRadius: 15, style: .continuous)
                )
                .shadow(
                    color: (manager.sessionRequested ? Color(hex: 0xEF4444) : Color(hex: 0x0A84FF)).opacity(0.32),
                    radius: 8, x: 0, y: 4
                )
            }
            .disabled(!manager.sessionRequested && !manager.isSupported)

            // Network ID chip (tappable to open settings)
            Button {
                showSettingsSheet = true
            } label: {
                VStack(spacing: 1) {
                    Text("NET ID")
                        .font(.system(size: 8.5, weight: .bold, design: .rounded))
                        .foregroundStyle(Color(hex: 0x64748B))
                    Text(manager.networkIdentifierText)
                        .font(.system(size: 11.5, weight: .bold, design: .monospaced))
                        .foregroundStyle(Color(hex: 0x0F172A))
                        .lineLimit(1)
                }
                .padding(.horizontal, 12)
                .frame(height: 46)
                .background(Color.white.opacity(0.78), in: RoundedRectangle(cornerRadius: 15, style: .continuous))
                .overlay(
                    RoundedRectangle(cornerRadius: 15, style: .continuous)
                        .stroke(Color(hex: 0xCBD5E1), lineWidth: 0.9)
                )
            }
        }
    }

    // MARK: - Settings Sheet

    private var settingsSheet: some View {
        NavigationStack {
            Form {
                Section("Cấu hình phiên DL-TDoA") {
                    HStack {
                        Text("Network ID (Session ID)")
                        Spacer()
                        TextField("707406378", text: $manager.networkIdentifierText)
                            .keyboardType(.numberPad)
                            .multilineTextAlignment(.trailing)
                            .font(.system(.body, design: .monospaced))
                            .disabled(manager.sessionRequested)
                    }
                    HStack {
                        Text("Discovery")
                        Spacer()
                        Text("BLE OOB (0xFFF3 / 0xFFF4)")
                            .font(.caption.monospaced())
                            .foregroundStyle(.secondary)
                    }
                    Toggle("Làm mượt vị trí (EMA Filter)", isOn: $useSmoothedPosition)
                    Toggle("Hiện đường đi (Trail)", isOn: $showTrail)
                    Toggle("Hiện thước kích thước phòng", isOn: $showDimensions)
                }

                Section("Trạng thái thiết bị") {
                    LabeledContent("UWB DL-TDoA", value: manager.isSupported ? "Hỗ trợ" : "Không hỗ trợ")
                    LabeledContent("Quyền Vị trí", value: manager.locationStatusText)
                    if !manager.isAuthorizedForLocation {
                        Button("Cấp quyền Vị trí") {
                            manager.requestLocationPermission()
                        }
                    }
                    LabeledContent("Tổng gói đã nhận", value: "\(manager.totalMeasurementsReceived)")
                    LabeledContent("Tần số cập nhật", value: String(format: "%.1f Hz", manager.updateRateHz))
                }

                Section {
                    Button("Xóa đường đi (Trail)") {
                        manager.clearTrail()
                    }
                    Button("Xóa toàn bộ dữ liệu đo", role: .destructive) {
                        manager.clearMeasurements()
                    }
                }
            }
            .navigationTitle("Cài đặt Định vị")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Xong") { showSettingsSheet = false }
                }
            }
        }
        .presentationDetents([.medium, .large])
    }

    // MARK: - Diagnostics & Logs Sheet

    private var diagnosticsAndLogsSheet: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 14) {
                    // Detailed Anchor Telemetry
                    VStack(alignment: .leading, spacing: 8) {
                        Text("Chi tiết Anchor (\(sortedAnchors.count))")
                            .font(.headline)
                        if sortedAnchors.isEmpty {
                            Text("Chưa nhận được đo đạc DL-TDoA.")
                                .font(.subheadline)
                                .foregroundStyle(.secondary)
                        } else {
                            ForEach(sortedAnchors) { obs in
                                let info = AnchorVisualInfo.forAddress(obs.address)
                                VStack(alignment: .leading, spacing: 4) {
                                    HStack {
                                        Circle().fill(info.color).frame(width: 9, height: 9)
                                        Text("\(info.label) (\(String(format: "0x%04X", obs.address)))")
                                            .font(.subheadline.bold().monospaced())
                                        Text(obs.measurementTypeDescription.uppercased())
                                            .font(.caption2.bold())
                                            .padding(.horizontal, 6)
                                            .padding(.vertical, 2)
                                            .background(info.color.opacity(0.15), in: Capsule())
                                            .foregroundStyle(info.color)
                                        Spacer()
                                        Text(String(format: "%.1f dBm", obs.signalStrength))
                                            .font(.caption.monospacedDigit().bold())
                                    }
                                    Text(String(format: "Coord (%@): (%.3f, %.3f, %.3f) m",
                                                obs.isRelative ? "rel" : "geo",
                                                obs.position3D.x, obs.position3D.y, obs.position3D.z))
                                        .font(.caption.monospacedDigit())
                                    Text(String(format: "rx - tx: %.9f s", obs.elapsedTime))
                                        .font(.caption.monospacedDigit())
                                        .foregroundStyle(.secondary)
                                }
                                .padding(10)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .background(Color(.tertiarySystemGroupedBackground), in: RoundedRectangle(cornerRadius: 12))
                            }
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding()
                    .background(Color(.secondarySystemGroupedBackground), in: RoundedRectangle(cornerRadius: 16))

                    // Diagnostics Actions
                    VStack(alignment: .leading, spacing: 8) {
                        Label("Diagnostics", systemImage: "stethoscope").font(.headline)
                        Text("Callbacks: \(manager.callbackCount) | Empty: \(manager.emptyCallbackCount) | Measurements: \(manager.totalMeasurementsReceived)")
                            .font(.caption.monospaced())
                            .foregroundStyle(.secondary)
                        HStack(spacing: 8) {
                            Button("Export Report") {
                                exportText = manager.diagnosticReport() + importedEvidence
                                showReport = true
                            }
                            .buttonStyle(.borderedProminent)
                            .controlSize(.small)

                            Button("Paste nearbyd…") {
                                showImport = true
                            }
                            .buttonStyle(.bordered)
                            .controlSize(.small)
                        }
                        if !importedSummary.isEmpty {
                            Text(importedSummary)
                                .font(.system(.caption, design: .monospaced))
                                .textSelection(.enabled)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding()
                    .background(Color(.secondarySystemGroupedBackground), in: RoundedRectangle(cornerRadius: 16))

                    // Logs
                    VStack(alignment: .leading, spacing: 10) {
                        HStack {
                            Label("Nhật ký hoạt động", systemImage: "terminal.fill").font(.headline)
                            Spacer()
                            Button { manager.copyLogsToClipboard() } label: { Image(systemName: "doc.on.doc") }
                                .buttonStyle(.bordered).controlSize(.mini).disabled(manager.logs.isEmpty)
                            Button { manager.clearLogs() } label: { Image(systemName: "xmark.bin") }
                                .buttonStyle(.bordered).controlSize(.mini).disabled(manager.logs.isEmpty)
                        }
                        HStack {
                            Picker("Filter", selection: $logFilter) {
                                ForEach(LogFilter.allCases) { f in Text(f.rawValue).tag(f) }
                            }
                            .pickerStyle(.segmented)
                            Toggle("PKT", isOn: $manager.logRawPackets)
                                .toggleStyle(.button)
                                .controlSize(.small)
                        }
                        LazyVStack(alignment: .leading, spacing: 6) {
                            ForEach(filteredLogs) { entry in
                                HStack(alignment: .top, spacing: 8) {
                                    Text(entry.level.rawValue)
                                        .font(.system(size: 10, weight: .bold, design: .monospaced))
                                        .foregroundStyle(color(for: entry.level))
                                        .frame(width: 34)
                                        .padding(.vertical, 2)
                                        .background(color(for: entry.level).opacity(0.15), in: RoundedRectangle(cornerRadius: 4))
                                    VStack(alignment: .leading, spacing: 1) {
                                        Text(entry.timeString)
                                            .font(.system(size: 10, design: .monospaced))
                                            .foregroundStyle(.secondary)
                                        Text(entry.message)
                                            .font(.system(size: 11.5, design: .monospaced))
                                            .textSelection(.enabled)
                                    }
                                }
                                Divider()
                            }
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding()
                    .background(Color(.secondarySystemGroupedBackground), in: RoundedRectangle(cornerRadius: 16))
                }
                .padding()
            }
            .background(Color(.systemGroupedBackground))
            .navigationTitle("Chẩn đoán & Log")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Xong") { showLogsSheet = false }
                }
            }
        }
    }

    private var importLogSheet: some View {
        NavigationStack {
            VStack(alignment: .leading, spacing: 12) {
                Text("Paste externally collected nearbyd text for quick summary analysis.").font(.caption)
                TextEditor(text: $importedText).font(.system(.caption, design: .monospaced))
                Button("Analyze imported text") {
                    importedSummary = NearbyLogAnalyzer.summary(importedText)
                    showImport = false
                }.buttonStyle(.borderedProminent)
            }
            .padding()
            .navigationTitle("Import nearbyd text")
            .toolbar { Button("Cancel") { showImport = false } }
        }
    }

    private var reportExportSheet: some View {
        NavigationStack {
            ScrollView {
                Text(exportText)
                    .font(.system(.caption, design: .monospaced))
                    .textSelection(.enabled)
                    .padding()
            }
            .navigationTitle("Diagnostic report")
            .toolbar {
                ShareLink(item: exportText) { Label("Share", systemImage: "square.and.arrow.up") }
                Button("Done") { showReport = false }
            }
        }
    }

    private var importedEvidence: String {
        importedSummary.isEmpty ? "" : "\n\n\(importedSummary)\nImported raw text:\n\(importedText)"
    }

    private func color(for level: LogLevel) -> Color {
        switch level {
        case .info: return .blue
        case .success: return .green
        case .packet: return .purple
        case .warning: return .orange
        case .error: return .red
        }
    }
}

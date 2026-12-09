import SwiftUI
import simd

// MARK: - Anchor Styling & Naming Helper

struct AnchorVisualInfo {
    let label: String
    let shortTag: String
    let roleBadge: String
    let color: Color

    static func forAddress(_ address: Int) -> AnchorVisualInfo {
        switch address {
        case 0xA1A1, 0x00A1:
            return AnchorVisualInfo(
                label: "Base A",
                shortTag: "A",
                roleBadge: "INIT",
                color: Color(red: 0.31, green: 0.27, blue: 0.90) // Indigo
            )
        case 0xA2A2, 0x00A2:
            return AnchorVisualInfo(
                label: "Base B",
                shortTag: "B",
                roleBadge: "RESP",
                color: Color(red: 0.55, green: 0.36, blue: 0.96) // Violet
            )
        case 0xA3A3, 0x00A3:
            return AnchorVisualInfo(
                label: "Base C",
                shortTag: "C",
                roleBadge: "RESP",
                color: Color(red: 0.06, green: 0.73, blue: 0.51) // Emerald
            )
        case 0xA4A4, 0x00A4:
            return AnchorVisualInfo(
                label: "Base D",
                shortTag: "D",
                roleBadge: "RESP",
                color: Color(red: 0.96, green: 0.62, blue: 0.04) // Amber
            )
        default:
            return AnchorVisualInfo(
                label: String(format: "0x%04X", address),
                shortTag: String(format: "%02X", address & 0xFF),
                roleBadge: "ANC",
                color: Color(red: 0.05, green: 0.65, blue: 0.91) // Sky
            )
        }
    }
}

private struct PreviewAnchor {
    let address: Int
    let x: Double
    let y: Double
}

private struct FurnitureRect {
    let x1: Double
    let y1: Double
    let x2: Double
    let y2: Double
    let fill: Color
    let stroke: Color
}

private struct WallSegment {
    let x1: Double
    let y1: Double
    let x2: Double
    let y2: Double
}

// MARK: - Architectural Floorplan Map View (975 x 1375 cm)

struct FloorplanMapView: View {
    let observations: [AnchorObservation]
    let solvedPosition: SolvedPosition?
    let positionTrail: [SIMD2<Double>]
    let showDimensions: Bool
    let showTrail: Bool
    let focusOnBases: Bool

    @State private var zoomScale: CGFloat = 1.0
    @State private var panOffset: CGSize = .zero
    @GestureState private var gestureZoom: CGFloat = 1.0
    @GestureState private var gesturePan: CGSize = .zero

    // Room physical dimensions in meters (ported 1:1 from radar_viewport.py: 975 x 1375 cm)
    static let roomWidthMeters: Double = 9.75
    static let roomHeightMeters: Double = 13.75

    // Reference coordinate frame used by radar_viewport.py floorplan primitives
    private static let refX0: Double = 48.5
    private static let refY0: Double = 33.5
    private static let refW: Double = 445.0
    private static let refH: Double = 635.5

    // Preview positions matching the 3-base bottom-left deployment (CA=3.20m, AD=3.36m)
    private static let defaultPreviewAnchors: [PreviewAnchor] = [
        PreviewAnchor(address: 0xA1A1, x: 0.80, y: 0.70),
        PreviewAnchor(address: 0xA3A3, x: 4.00, y: 0.70),
        PreviewAnchor(address: 0xA4A4, x: 0.80, y: 4.06),
    ]

    private static let furniture: [FurnitureRect] = [
        // Top-left 5 blue-grey cabinets
        FurnitureRect(x1: 55.0, y1: 37.0, x2: 103.5, y2: 66.0, fill: Color(hex: 0xA6B6C3), stroke: Color(hex: 0x8395A2)),
        FurnitureRect(x1: 105.0, y1: 37.0, x2: 153.0, y2: 66.0, fill: Color(hex: 0xA6B6C3), stroke: Color(hex: 0x8395A2)),
        FurnitureRect(x1: 154.5, y1: 37.0, x2: 202.0, y2: 66.0, fill: Color(hex: 0xA6B6C3), stroke: Color(hex: 0x8395A2)),
        FurnitureRect(x1: 203.5, y1: 37.0, x2: 250.5, y2: 66.0, fill: Color(hex: 0xA6B6C3), stroke: Color(hex: 0x8395A2)),
        FurnitureRect(x1: 253.0, y1: 37.0, x2: 295.0, y2: 66.0, fill: Color(hex: 0xA6B6C3), stroke: Color(hex: 0x8395A2)),
        // Top-left vertical desk & lower row
        FurnitureRect(x1: 55.0, y1: 134.0, x2: 84.0, y2: 182.0, fill: Color(hex: 0xA6B6C3), stroke: Color(hex: 0x8395A2)),
        FurnitureRect(x1: 51.5, y1: 187.0, x2: 110.5, y2: 218.5, fill: Color(hex: 0xA0A5AA), stroke: Color(hex: 0x8A9096)),
        FurnitureRect(x1: 124.0, y1: 189.0, x2: 173.0, y2: 218.0, fill: Color(hex: 0xA3B8C2), stroke: Color(hex: 0x8398A3)),
        FurnitureRect(x1: 188.0, y1: 189.0, x2: 236.5, y2: 218.0, fill: Color(hex: 0xA3B8C2), stroke: Color(hex: 0x8398A3)),
        // Top-right long grey cabinet block
        FurnitureRect(x1: 433.0, y1: 36.0, x2: 491.5, y2: 274.5, fill: Color(hex: 0xA0A4A9), stroke: Color(hex: 0x8C9096)),
        // Middle-right conference / demo table
        FurnitureRect(x1: 372.0, y1: 359.0, x2: 491.5, y2: 417.0, fill: Color(hex: 0x8BA7B3), stroke: Color(hex: 0x75909C)),
        // Bottom-left storage + vertical desk + 2 bottom desks + right vertical desk
        FurnitureRect(x1: 51.0, y1: 523.0, x2: 70.0, y2: 598.0, fill: Color(hex: 0xA0A5AA), stroke: Color(hex: 0x8A9096)),
        FurnitureRect(x1: 75.0, y1: 482.0, x2: 103.0, y2: 599.0, fill: Color(hex: 0xA3B8C2), stroke: Color(hex: 0x8398A3)),
        FurnitureRect(x1: 74.0, y1: 632.0, x2: 191.0, y2: 660.5, fill: Color(hex: 0xA3B8C2), stroke: Color(hex: 0x8398A3)),
        FurnitureRect(x1: 196.0, y1: 632.0, x2: 313.0, y2: 660.5, fill: Color(hex: 0xA3B8C2), stroke: Color(hex: 0x8398A3)),
        FurnitureRect(x1: 310.0, y1: 501.0, x2: 338.5, y2: 617.5, fill: Color(hex: 0xA3B8C2), stroke: Color(hex: 0x8398A3)),
    ]

    private static let walls: [WallSegment] = [
        // Outer perimeter (with top-right entrance opening x=379..433)
        WallSegment(x1: 48.5, y1: 33.5, x2: 379.0, y2: 33.5),
        WallSegment(x1: 433.0, y1: 33.5, x2: 493.5, y2: 33.5),
        WallSegment(x1: 48.5, y1: 33.5, x2: 48.5, y2: 669.0),
        WallSegment(x1: 493.5, y1: 33.5, x2: 493.5, y2: 669.0),
        WallSegment(x1: 48.5, y1: 669.0, x2: 493.5, y2: 669.0),
        // Top-left inner room & doorway
        WallSegment(x1: 297.0, y1: 33.5, x2: 297.0, y2: 130.0),
        WallSegment(x1: 272.0, y1: 130.0, x2: 297.0, y2: 130.0),
        WallSegment(x1: 272.0, y1: 170.0, x2: 272.0, y2: 220.5),
        WallSegment(x1: 48.5, y1: 220.5, x2: 272.0, y2: 220.5),
        // Middle-left utility / WC perimeter + step-down notch
        WallSegment(x1: 48.5, y1: 296.0, x2: 257.5, y2: 296.0),
        WallSegment(x1: 257.5, y1: 296.0, x2: 257.5, y2: 458.0),
        WallSegment(x1: 207.5, y1: 458.0, x2: 257.5, y2: 458.0),
        WallSegment(x1: 207.5, y1: 427.5, x2: 207.5, y2: 458.0),
        WallSegment(x1: 48.5, y1: 427.5, x2: 207.5, y2: 427.5),
        // Bottom-right room walls
        WallSegment(x1: 346.5, y1: 501.5, x2: 346.5, y2: 669.0),
        WallSegment(x1: 346.5, y1: 501.5, x2: 493.5, y2: 501.5),
        WallSegment(x1: 346.5, y1: 589.5, x2: 493.5, y2: 589.5),
    ]

    var body: some View {
        TimelineView(.animation(paused: solvedPosition == nil && observations.isEmpty)) { timeline in
            let phase = timeline.date.timeIntervalSinceReferenceDate
            Canvas { context, size in
                renderFloorplan(context: context, size: size, timePhase: phase)
            }
        }
        .background(Color(hex: 0xEFEFE9))
        .contentShape(Rectangle())
        .gesture(
            SimultaneousGesture(
                MagnificationGesture()
                    .updating($gestureZoom) { value, state, _ in
                        state = value
                    }
                    .onEnded { value in
                        zoomScale = min(max(zoomScale * value, 0.8), 4.5)
                    },
                DragGesture()
                    .updating($gesturePan) { value, state, _ in
                        state = value.translation
                    }
                    .onEnded { value in
                        panOffset = CGSize(
                            width: panOffset.width + value.translation.width,
                            height: panOffset.height + value.translation.height
                        )
                    }
            )
        )
        .onTapGesture(count: 2) {
            withAnimation(.spring(response: 0.35, dampingFraction: 0.82)) {
                zoomScale = 1.0
                panOffset = .zero
            }
        }
        .onChange(of: focusOnBases) { _, focused in
            withAnimation(.spring(response: 0.42, dampingFraction: 0.85)) {
                if focused {
                    zoomScale = 1.85
                    panOffset = CGSize(width: 75, height: -115)
                } else {
                    zoomScale = 1.0
                    panOffset = .zero
                }
            }
        }
    }

    // MARK: - Geometry Transform

    private struct MapTransform {
        let originX: CGFloat
        let originY: CGFloat
        let roomW: CGFloat
        let roomH: CGFloat
        let pxPerMeter: CGFloat

        /// Convert room meters (origin bottom-left, +X right, +Y up) -> screen CGPoint
        func meterPoint(x: Double, y: Double) -> CGPoint {
            CGPoint(
                x: originX + CGFloat(x) * pxPerMeter,
                y: (originY + roomH) - CGFloat(y) * pxPerMeter
            )
        }

        /// Convert reference floorplan pixel coords -> screen CGPoint
        func refPoint(x: Double, y: Double) -> CGPoint {
            let nx = (x - FloorplanMapView.refX0) / FloorplanMapView.refW
            let ny = (y - FloorplanMapView.refY0) / FloorplanMapView.refH
            return CGPoint(
                x: originX + CGFloat(nx) * roomW,
                y: originY + CGFloat(ny) * roomH
            )
        }

        func refRect(x1: Double, y1: Double, x2: Double, y2: Double) -> CGRect {
            let p1 = refPoint(x: x1, y: y1)
            let p2 = refPoint(x: x2, y: y2)
            return CGRect(x: p1.x, y: p1.y, width: p2.x - p1.x, height: p2.y - p1.y)
        }
    }

    private func computeTransform(for size: CGSize) -> MapTransform {
        let padX: CGFloat = showDimensions ? 42 : 20
        let padTop: CGFloat = showDimensions ? 66 : 56
        let padBottom: CGFloat = showDimensions ? 34 : 20

        let availW = max(size.width - padX * 2, 100)
        let availH = max(size.height - padTop - padBottom, 100)
        let basePxPerM = min(
            availW / CGFloat(Self.roomWidthMeters),
            availH / CGFloat(Self.roomHeightMeters)
        )

        let effZoom = min(max(zoomScale * gestureZoom, 0.75), 5.0)
        let pxPerM = basePxPerM * effZoom
        let rw = CGFloat(Self.roomWidthMeters) * pxPerM
        let rh = CGFloat(Self.roomHeightMeters) * pxPerM

        let centerX = size.width * 0.5 + panOffset.width + gesturePan.width
        let centerY = padTop + availH * 0.5 + panOffset.height + gesturePan.height

        return MapTransform(
            originX: centerX - rw * 0.5,
            originY: centerY - rh * 0.5,
            roomW: rw,
            roomH: rh,
            pxPerMeter: pxPerM
        )
    }

    // MARK: - Main Render Pipeline

    private func renderFloorplan(context: GraphicsContext, size: CGSize, timePhase: TimeInterval) {
        let tf = computeTransform(for: size)
        let roomRect = CGRect(x: tf.originX, y: tf.originY, width: tf.roomW, height: tf.roomH)

        // 1. Subtle architectural drop shadow + warm cream room floor
        context.drawLayer { layer in
            layer.addFilter(.shadow(color: Color.black.opacity(0.08), radius: 14, x: 0, y: 6))
            layer.fill(Path(roundedRect: roomRect, cornerRadius: 3), with: .color(Color(hex: 0xFDFCF7)))
        }

        // 2. 1-meter dotted metric grid inside room
        var gridPath = Path()
        for xm in 1...Int(Self.roomWidthMeters) {
            let gx = tf.originX + CGFloat(xm) * tf.pxPerMeter
            gridPath.move(to: CGPoint(x: gx, y: tf.originY))
            gridPath.addLine(to: CGPoint(x: gx, y: tf.originY + tf.roomH))
        }
        for ym in 1...Int(Self.roomHeightMeters) {
            let gy = (tf.originY + tf.roomH) - CGFloat(ym) * tf.pxPerMeter
            gridPath.move(to: CGPoint(x: tf.originX, y: gy))
            gridPath.addLine(to: CGPoint(x: tf.originX + tf.roomW, y: gy))
        }
        context.stroke(
            gridPath,
            with: .color(Color(hex: 0x94A3B8).opacity(0.22)),
            style: StrokeStyle(lineWidth: 0.8, dash: [2.5, 4.0])
        )

        // 3. Colored architectural zones
        let wcMain = tf.refRect(x1: 48.5, y1: 296.0, x2: 257.5, y2: 427.5)
        let wcNotch = tf.refRect(x1: 207.5, y1: 427.5, x2: 257.5, y2: 458.0)
        context.fill(Path(wcMain), with: .color(Color(hex: 0xE3E7E5)))
        context.fill(Path(wcNotch), with: .color(Color(hex: 0xE3E7E5)))

        let sageRoom = tf.refRect(x1: 346.5, y1: 501.5, x2: 493.5, y2: 589.5)
        let lowerBay = tf.refRect(x1: 346.5, y1: 589.5, x2: 493.5, y2: 669.0)
        context.fill(Path(sageRoom), with: .color(Color(hex: 0xB3C7BA)))
        context.fill(Path(lowerBay), with: .color(.white))

        // 4. Desks, cabinets & furniture blocks
        for item in Self.furniture {
            let rect = tf.refRect(x1: item.x1, y1: item.y1, x2: item.x2, y2: item.y2)
            let p = Path(roundedRect: rect, cornerRadius: 1.5)
            context.fill(p, with: .color(item.fill))
            context.stroke(p, with: .color(item.stroke), lineWidth: 0.9)
        }

        // 5. Structural walls with doorway openings
        var wallPath = Path()
        for seg in Self.walls {
            wallPath.move(to: tf.refPoint(x: seg.x1, y: seg.y1))
            wallPath.addLine(to: tf.refPoint(x: seg.x2, y: seg.y2))
        }
        let wallWidth = min(max(tf.pxPerMeter * 0.085, 2.2), 5.0)
        context.stroke(
            wallPath,
            with: .color(Color(hex: 0x525D66)),
            style: StrokeStyle(lineWidth: wallWidth, lineCap: .square, lineJoin: .miter)
        )

        // 6. Optional architectural dimension frame
        if showDimensions {
            drawDimensionFrame(context: context, roomRect: roomRect)
        }

        // 7. Origin axis indicator O(0,0) at bottom-left corner
        drawOriginMarker(context: context, tf: tf)

        // 8. Active anchor baseline polygon + Anchor Pins (or preview pins if none live yet)
        let now = Date()
        let liveAnchors = observations
            .filter { $0.position3D.x.isFinite && $0.position3D.y.isFinite }
            .sorted { $0.address < $1.address }

        if liveAnchors.isEmpty {
            drawPreviewAnchors(context: context, tf: tf)
        } else {
            drawAnchorPolygon(context: context, tf: tf, anchors: liveAnchors)
            for obs in liveAnchors {
                let age = now.timeIntervalSince(obs.updatedAt)
                drawLiveAnchor(context: context, tf: tf, obs: obs, isFresh: age <= 2.5, timePhase: timePhase)
            }
        }

        // 9. Walking path trail
        if showTrail && positionTrail.count >= 2 {
            drawTrail(context: context, tf: tf)
        }

        // 10. Hero Solved iPhone Position Dot (pulsing Apple Maps style)
        if let pos = solvedPosition {
            drawUserPosition(context: context, tf: tf, pos: pos, timePhase: timePhase)
        }
    }

    // MARK: - Sub-Renderers

    private func drawDimensionFrame(context: GraphicsContext, roomRect: CGRect) {
        let accentRed = Color(hex: 0xEF4444).opacity(0.65)
        context.stroke(Path(roomRect), with: .color(accentRed), lineWidth: 1.1)

        let corners = [
            CGPoint(x: roomRect.minX, y: roomRect.minY),
            CGPoint(x: roomRect.maxX, y: roomRect.minY),
            CGPoint(x: roomRect.minX, y: roomRect.maxY),
            CGPoint(x: roomRect.maxX, y: roomRect.maxY),
        ]
        for pt in corners {
            let dot = Path(ellipseIn: CGRect(x: pt.x - 3.5, y: pt.y - 3.5, width: 7, height: 7))
            context.fill(dot, with: .color(.white))
            context.stroke(dot, with: .color(Color(hex: 0xEF4444)), lineWidth: 1.5)
        }

        drawDimPill(context: context, text: "977 cm", at: CGPoint(x: roomRect.midX, y: roomRect.minY - 12))
        drawDimPill(context: context, text: "988 cm", at: CGPoint(x: roomRect.midX, y: roomRect.maxY + 13))
        drawDimPill(context: context, text: "1388 cm", at: CGPoint(x: roomRect.minX - 24, y: roomRect.midY))
        drawDimPill(context: context, text: "1384 cm", at: CGPoint(x: roomRect.maxX + 24, y: roomRect.midY))
    }

    private func drawDimPill(context: GraphicsContext, text: String, at center: CGPoint) {
        let resolved = context.resolve(
            Text(text)
                .font(.system(size: 9.5, weight: .semibold, design: .rounded))
                .foregroundStyle(Color(hex: 0x334155))
        )
        let textSize = resolved.measure(in: CGSize(width: 120, height: 24))
        let pillRect = CGRect(
            x: center.x - textSize.width * 0.5 - 5,
            y: center.y - textSize.height * 0.5 - 2,
            width: textSize.width + 10,
            height: textSize.height + 4
        )
        let pillPath = Path(roundedRect: pillRect, cornerRadius: 5)
        context.fill(pillPath, with: .color(.white.opacity(0.92)))
        context.stroke(pillPath, with: .color(Color(hex: 0xCBD5E1)), lineWidth: 0.7)
        context.draw(resolved, at: center, anchor: .center)
    }

    private func drawOriginMarker(context: GraphicsContext, tf: MapTransform) {
        let o = tf.meterPoint(x: 0, y: 0)
        let axisLen: CGFloat = min(max(tf.pxPerMeter * 0.55, 16), 28)

        var xAxis = Path()
        xAxis.move(to: o)
        xAxis.addLine(to: CGPoint(x: o.x + axisLen, y: o.y))
        context.stroke(xAxis, with: .color(Color(hex: 0xEF4444).opacity(0.75)), lineWidth: 1.5)

        var yAxis = Path()
        yAxis.move(to: o)
        yAxis.addLine(to: CGPoint(x: o.x, y: o.y - axisLen))
        context.stroke(yAxis, with: .color(Color(hex: 0x10B981).opacity(0.75)), lineWidth: 1.5)

        let label = context.resolve(
            Text("O")
                .font(.system(size: 8.5, weight: .bold, design: .monospaced))
                .foregroundStyle(Color(hex: 0x64748B))
        )
        context.draw(label, at: CGPoint(x: o.x - 8, y: o.y + 8), anchor: .center)
    }

    private func drawPreviewAnchors(context: GraphicsContext, tf: MapTransform) {
        // Dashed preview triangle connecting default 3-base layout
        var tri = Path()
        for (idx, a) in Self.defaultPreviewAnchors.enumerated() {
            let p = tf.meterPoint(x: a.x, y: a.y)
            if idx == 0 { tri.move(to: p) } else { tri.addLine(to: p) }
        }
        tri.closeSubpath()
        context.fill(tri, with: .color(Color(hex: 0x4F46E5).opacity(0.04)))
        context.stroke(
            tri,
            with: .color(Color(hex: 0x64748B).opacity(0.35)),
            style: StrokeStyle(lineWidth: 1.1, dash: [5, 5])
        )

        for a in Self.defaultPreviewAnchors {
            let pt = tf.meterPoint(x: a.x, y: a.y)
            let info = AnchorVisualInfo.forAddress(a.address)
            let ring = Path(ellipseIn: CGRect(x: pt.x - 9, y: pt.y - 9, width: 18, height: 18))
            context.fill(ring, with: .color(.white.opacity(0.85)))
            context.stroke(
                ring,
                with: .color(info.color.opacity(0.65)),
                style: StrokeStyle(lineWidth: 1.8, dash: [3, 2])
            )
            let tagText = context.resolve(
                Text(info.shortTag)
                    .font(.system(size: 10, weight: .bold, design: .rounded))
                    .foregroundStyle(info.color.opacity(0.85))
            )
            context.draw(tagText, at: pt, anchor: .center)
            drawAnchorBadge(
                context: context,
                title: info.label,
                subtitle: String(format: "%.2f, %.2f m", a.x, a.y),
                accent: info.color.opacity(0.75),
                at: CGPoint(x: pt.x, y: pt.y - 22)
            )
        }
    }

    private func drawAnchorPolygon(context: GraphicsContext, tf: MapTransform, anchors: [AnchorObservation]) {
        guard anchors.count >= 3 else { return }
        let pts = anchors.map { tf.meterPoint(x: $0.position3D.x, y: $0.position3D.y) }
        // Sort around centroid so polygon never self-intersects
        let cx = pts.map(\.x).reduce(0, +) / CGFloat(pts.count)
        let cy = pts.map(\.y).reduce(0, +) / CGFloat(pts.count)
        let ordered = pts.sorted { atan2($0.y - cy, $0.x - cx) < atan2($1.y - cy, $1.x - cx) }

        var poly = Path()
        for (idx, p) in ordered.enumerated() {
            if idx == 0 { poly.move(to: p) } else { poly.addLine(to: p) }
        }
        poly.closeSubpath()

        context.fill(poly, with: .color(Color(hex: 0x2563EB).opacity(0.055)))
        context.stroke(
            poly,
            with: .color(Color(hex: 0x3B82F6).opacity(0.35)),
            style: StrokeStyle(lineWidth: 1.2, dash: [5, 4])
        )
    }

    private func drawLiveAnchor(
        context: GraphicsContext,
        tf: MapTransform,
        obs: AnchorObservation,
        isFresh: Bool,
        timePhase: TimeInterval
    ) {
        let pt = tf.meterPoint(x: obs.position3D.x, y: obs.position3D.y)
        let info = AnchorVisualInfo.forAddress(obs.address)
        let opacity: Double = isFresh ? 1.0 : 0.45

        // Soft animated RF pulse around active anchor
        if isFresh {
            let ripple = CGFloat((timePhase * 0.7).truncatingRemainder(dividingBy: 1.0))
            let r = 11.0 + ripple * 16.0
            let ripplePath = Path(ellipseIn: CGRect(x: pt.x - r, y: pt.y - r, width: r * 2, height: r * 2))
            context.stroke(
                ripplePath,
                with: .color(info.color.opacity(Double(1.0 - ripple) * 0.35)),
                lineWidth: 1.4
            )
        }

        // Outer white halo + colored pin body
        context.drawLayer { layer in
            layer.addFilter(.shadow(color: info.color.opacity(0.32), radius: 5, x: 0, y: 2))
            let outer = Path(ellipseIn: CGRect(x: pt.x - 11.5, y: pt.y - 11.5, width: 23, height: 23))
            layer.fill(outer, with: .color(.white.opacity(opacity)))
            let inner = Path(ellipseIn: CGRect(x: pt.x - 9.0, y: pt.y - 9.0, width: 18, height: 18))
            layer.fill(inner, with: .color(info.color.opacity(opacity)))
        }

        let letter = context.resolve(
            Text(info.shortTag)
                .font(.system(size: 10.5, weight: .heavy, design: .rounded))
                .foregroundStyle(.white)
        )
        context.draw(letter, at: pt, anchor: .center)

        drawAnchorBadge(
            context: context,
            title: "\(info.label) • \(Int(obs.signalStrength.rounded())) dBm",
            subtitle: String(format: "%.2f, %.2f m", obs.position3D.x, obs.position3D.y),
            accent: info.color.opacity(opacity),
            at: CGPoint(x: pt.x, y: pt.y - 25)
        )
    }

    private func drawAnchorBadge(
        context: GraphicsContext,
        title: String,
        subtitle: String,
        accent: Color,
        at center: CGPoint
    ) {
        let titleRes = context.resolve(
            Text(title)
                .font(.system(size: 9.5, weight: .bold, design: .rounded))
                .foregroundStyle(Color(hex: 0x0F172A))
        )
        let subRes = context.resolve(
            Text(subtitle)
                .font(.system(size: 8.0, weight: .medium, design: .monospaced))
                .foregroundStyle(Color(hex: 0x475569))
        )
        let tSize = titleRes.measure(in: CGSize(width: 160, height: 20))
        let sSize = subRes.measure(in: CGSize(width: 160, height: 16))
        let boxW = max(tSize.width, sSize.width) + 12
        let boxH = tSize.height + sSize.height + 5
        let rect = CGRect(x: center.x - boxW * 0.5, y: center.y - boxH * 0.5, width: boxW, height: boxH)
        let pill = Path(roundedRect: rect, cornerRadius: 7)

        context.drawLayer { layer in
            layer.addFilter(.shadow(color: Color.black.opacity(0.08), radius: 4, x: 0, y: 2))
            layer.fill(pill, with: .color(.white.opacity(0.94)))
        }
        context.stroke(pill, with: .color(accent.opacity(0.45)), lineWidth: 1.0)
        context.draw(titleRes, at: CGPoint(x: center.x, y: rect.minY + 2.5 + tSize.height * 0.5), anchor: .center)
        context.draw(subRes, at: CGPoint(x: center.x, y: rect.maxY - 2.5 - sSize.height * 0.5), anchor: .center)
    }

    private func drawTrail(context: GraphicsContext, tf: MapTransform) {
        let count = positionTrail.count
        guard count >= 2 else { return }
        for i in 1..<count {
            let p0 = tf.meterPoint(x: positionTrail[i - 1].x, y: positionTrail[i - 1].y)
            let p1 = tf.meterPoint(x: positionTrail[i].x, y: positionTrail[i].y)
            let frac = Double(i) / Double(count)
            var seg = Path()
            seg.move(to: p0)
            seg.addLine(to: p1)
            context.stroke(
                seg,
                with: .color(Color(hex: 0x0A84FF).opacity(0.12 + frac * 0.65)),
                style: StrokeStyle(lineWidth: CGFloat(1.5 + frac * 2.2), lineCap: .round)
            )
        }
    }

    private func drawUserPosition(
        context: GraphicsContext,
        tf: MapTransform,
        pos: SolvedPosition,
        timePhase: TimeInterval
    ) {
        let pt = tf.meterPoint(x: pos.x, y: pos.y)

        // 1. RMS accuracy halo (clamped 0.25m..1.6m)
        let accuracyM = min(max(pos.residualMeters, 0.25), 1.60)
        let haloR = CGFloat(accuracyM) * tf.pxPerMeter
        let haloPath = Path(ellipseIn: CGRect(x: pt.x - haloR, y: pt.y - haloR, width: haloR * 2, height: haloR * 2))
        context.fill(haloPath, with: .color(Color(hex: 0x0A84FF).opacity(0.12)))
        context.stroke(haloPath, with: .color(Color(hex: 0x0A84FF).opacity(0.32)), lineWidth: 1.0)

        // 2. Breathing outer pulse ring
        let pulse = CGFloat((sin(timePhase * 3.0) + 1.0) * 0.5) // 0..1
        let pulseR: CGFloat = 13.0 + pulse * 10.0
        let pulsePath = Path(ellipseIn: CGRect(x: pt.x - pulseR, y: pt.y - pulseR, width: pulseR * 2, height: pulseR * 2))
        context.fill(pulsePath, with: .color(Color(hex: 0x0A84FF).opacity(Double(0.24 - pulse * 0.16))))

        // 3. Crisp Apple Maps-style glowing blue core dot
        context.drawLayer { layer in
            layer.addFilter(.shadow(color: Color(hex: 0x0A84FF).opacity(0.45), radius: 7, x: 0, y: 2))
            let whiteRing = Path(ellipseIn: CGRect(x: pt.x - 10.5, y: pt.y - 10.5, width: 21, height: 21))
            layer.fill(whiteRing, with: .color(.white))
            let blueCore = Path(ellipseIn: CGRect(x: pt.x - 7.5, y: pt.y - 7.5, width: 15, height: 15))
            layer.fill(blueCore, with: .color(Color(hex: 0x0A84FF)))
        }

        // Specular highlight dot
        let gloss = Path(ellipseIn: CGRect(x: pt.x - 3.5, y: pt.y - 4.0, width: 4.0, height: 3.0))
        context.fill(gloss, with: .color(.white.opacity(0.55)))

        // 4. Floating coordinate pill below dot
        let coordText = context.resolve(
            Text(String(format: "iPhone  %.2f, %.2f m", pos.x, pos.y))
                .font(.system(size: 10.0, weight: .bold, design: .rounded))
                .foregroundStyle(.white)
        )
        let tSize = coordText.measure(in: CGSize(width: 170, height: 22))
        let pillCenter = CGPoint(x: pt.x, y: pt.y + 24)
        let pillRect = CGRect(
            x: pillCenter.x - tSize.width * 0.5 - 8,
            y: pillCenter.y - tSize.height * 0.5 - 3,
            width: tSize.width + 16,
            height: tSize.height + 6
        )
        let pill = Path(roundedRect: pillRect, cornerRadius: 9)
        context.drawLayer { layer in
            layer.addFilter(.shadow(color: Color.black.opacity(0.18), radius: 5, x: 0, y: 2))
            layer.fill(pill, with: .color(Color(hex: 0x0F172A).opacity(0.90)))
        }
        context.draw(coordText, at: pillCenter, anchor: .center)
    }
}

// MARK: - Color Hex Helper

extension Color {
    init(hex: UInt32, alpha: Double = 1.0) {
        let r = Double((hex >> 16) & 0xFF) / 255.0
        let g = Double((hex >> 8) & 0xFF) / 255.0
        let b = Double(hex & 0xFF) / 255.0
        self.init(.sRGB, red: r, green: g, blue: b, opacity: alpha)
    }
}

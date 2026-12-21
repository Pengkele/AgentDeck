import SwiftUI

// MAGIX 磁蓝 · Follow system appearance and Dynamic Type.
enum AXPalette {
    private static func color(_ light: Int, _ dark: Int) -> Color {
        Color(uiColor: UIColor { traits in
            let value = traits.userInterfaceStyle == .dark ? dark : light
            return UIColor(
                red: CGFloat(value >> 16 & 255) / 255,
                green: CGFloat(value >> 8 & 255) / 255,
                blue: CGFloat(value & 255) / 255,
                alpha: 1
            )
        })
    }

    static let ink = color(0x122640, 0xEDF4FF)
    static let muted = color(0x526880, 0xA3B7D1)
    static let accent = color(0x145BDA, 0x9CC3FF)
    static let success = color(0x006C63, 0x78E1CE)
    static let caution = color(0x91460E, 0xFFBD7A)
    static let danger = color(0xB02F42, 0xFF99A4)
    static let surface = color(0xF3F6FB, 0x0D1524)
    static let panel = color(0xFFFFFF, 0x172237)
    static let sky = color(0xDBF1F6, 0x0C2936)
    static let blue = Color(red: 0.078, green: 0.357, blue: 0.855)
    static let cyan = Color(red: 0, green: 0.788, blue: 0.792)
}

struct AXBackdrop: View {
    var body: some View {
        LinearGradient(
            colors: [AXPalette.sky, AXPalette.surface],
            startPoint: .topLeading, endPoint: UnitPoint(x: 0.16, y: 0.42)
        )
        .ignoresSafeArea()
    }
}

/// A pair of magnetic field lines inspired by the MAGIX workspace header.
struct MagneticField: View {
    var body: some View {
        Canvas { context, size in
            let w = size.width, h = size.height
            for i in 0 ..< 27 {
                let t = CGFloat(i) / 26
                var curve = Path()
                curve.move(to: CGPoint(x: -w * 0.1, y: h * (0.65 + t * 0.5)))
                curve.addCurve(
                    to: CGPoint(x: w * 1.04, y: h * (0.7 - t * 0.6)),
                    control1: CGPoint(x: w * 0.42, y: h * (1.15 - t)),
                    control2: CGPoint(x: w * 0.6, y: h * (t * 1.6 - 0.2))
                )
                context.stroke(
                    curve,
                    with: .linearGradient(
                        Gradient(colors: [.clear, AXPalette.cyan.opacity(0.36), .white.opacity(0.56)]),
                        startPoint: CGPoint(x: w * 0.28, y: 0),
                        endPoint: CGPoint(x: w, y: 0)
                    ),
                    lineWidth: i.isMultiple(of: 9) ? 1.1 : 0.55
                )
            }
        }
        .background(LinearGradient(
            colors: [Color(red: 0.035, green: 0.102, blue: 0.24),
                     Color(red: 0.05, green: 0.24, blue: 0.54),
                     Color(red: 0.01, green: 0.38, blue: 0.45)],
            startPoint: .leading, endPoint: .trailing
        ))
        .accessibilityHidden(true)
        .allowsHitTesting(false)
    }
}

struct StatusPill: View {
    let title: String
    var color = AXPalette.accent

    init(_ title: String, color: Color = AXPalette.accent) {
        self.title = title
        self.color = color
    }

    var body: some View {
        Text(title)
            .font(.caption.weight(.semibold))
            .foregroundStyle(color)
            .padding(.vertical, 5)
            .padding(.horizontal, 9)
            .background(color.opacity(0.10), in: Capsule())
            .fixedSize(horizontal: false, vertical: true)
    }
}

struct AXSymbol: View {
    let name: String
    var color = AXPalette.accent

    var body: some View {
        Image(systemName: name)
            .font(.body.weight(.medium))
            .foregroundStyle(color)
            .frame(width: 36, height: 36)
            .background(color.opacity(0.09), in: RoundedRectangle(cornerRadius: 11))
            .accessibilityHidden(true)
    }
}

extension View {
    func axPanel() -> some View {
        let shape = RoundedRectangle(cornerRadius: 19, style: .continuous)
        return self
            .padding(17)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(AXPalette.panel, in: shape)
            .overlay(shape.strokeBorder(AXPalette.muted.opacity(0.14), lineWidth: 0.7))
            .contentShape(shape)
    }

    func axPage() -> some View {
        scrollContentBackground(.hidden)
            .background(AXBackdrop())
    }

    func axError(_ message: Binding<String?>) -> some View {
        alert("操作未完成", isPresented: Binding(
            get: { message.wrappedValue != nil },
            set: { if !$0 { message.wrappedValue = nil } }
        )) {
            Button("知道了", role: .cancel) {}
        } message: {
            Text(message.wrappedValue ?? "")
        }
    }

    func axPrimaryAction() -> some View {
        buttonStyle(.borderedProminent)
            .controlSize(.large)
            .buttonBorderShape(.roundedRectangle(radius: 14))
            .tint(AXPalette.blue)
            .foregroundStyle(.white)
    }
}

extension String {
    var trimmed: String { trimmingCharacters(in: .whitespacesAndNewlines) }
}

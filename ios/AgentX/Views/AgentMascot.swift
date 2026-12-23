import SwiftUI

/// The surrounding member row provides the name and status for VoiceOver.
struct AgentMascot: View {
    let role: String
    let number: Int
    let state: String
    let step: String
    var costume: Int? = nil

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.scenePhase) private var phase
    @Environment(\.isLuminanceReduced) private var dimmed

    var body: some View {
        Group {
            if state == "working" && phase == .active && !reduceMotion && !dimmed {
                let interval = ProcessInfo.processInfo.isLowPowerModeEnabled ? 1.0 / 10 : 1.0 / 24
                TimelineView(.animation(minimumInterval: interval)) { tick in
                    portrait(at: tick.date)
                }
            } else {
                portrait(at: nil)
            }
        }
        .allowsHitTesting(false)
        .accessibilityHidden(true)
    }

    private func portrait(at date: Date?) -> some View {
        Canvas { context, size in
            let side = min(size.width, size.height)
            guard side > 0 else { return }
            context.translateBy(x: (size.width - side) / 2, y: (size.height - side) / 2)
            context.scaleBy(x: side / 120, y: side / 120)
            let actor = Animal(role: role, number: number)
            let pose = Pose(state: state, date: date, number: number)
            if let costume, costume >= 0, let style = Costume(rawValue: costume % 16) {
                Companion(style: style, variant: costume / 16, pose: pose, step: step).paint(Pen(context))
            } else {
                Portrait(animal: actor, pose: pose, job: Job(actor, step: step)).paint(Pen(context))
            }
        }
    }
}


// The ID describes an original costume, independent of the text alias or model.
// Stable slot numbers allow the service to add families without breaking older apps.
enum Costume: Int, CaseIterable {
    case pilot, rover, element, letter, orbit, detective, DJ, prism, wisp, console, ember, magnet
}

private struct Companion {
    let style: Costume
    let variant: Int
    let pose: Pose
    let step: String

    private let ink = 0x26304F
    private let light = 0xFFF8DF
    private let aqua = 0x80FAE6
    private var colors: (Int, Int) {
        let palette = [(0x8AE5FF, 0x377EDD), (0xFFA58C, 0xDF4762), (0xACF7C3, 0x28A997),
                       (0xDBC0FF, 0x815DE0), (0xFFE588, 0xF3843D), (0xF5B8F6, 0xC05FC9)]
        return palette[(style.rawValue + variant % palette.count) % palette.count]
    }

    func paint(_ p: Pen) {
        let (hi, lo) = colors
        p.faded(0.14).oval(60, 111, 86, 11, ink)
        let body = p.shift(0, pose.beat * 2)
        for side in [p, p.mirror] {
            side.box(31, 95, 22, 17, 8, hi, lo, ink, 2)
            side.stroke(join((35,106),(46,106)), light, 2.5)
        }
        body.box(31, 64, 58, 41, 18, hi, lo, ink, 2.5)
        body.box(40, 77, 40, 22, 8, light, 0xFFD1A4, ink)
        let head = body.turn(pose.tilt, at: 60, 65)
        helmet(head, hi, lo)
        eyes(head)
        let board = body.turn(-pose.beat * 3, at: 60, 88)
        board.box(35, 79, 50, 24, 7, 0x475379, ink, ink, 2)
        if style == .element || style == .letter {
            let glyph = style == .element
                ? ["He", "Li", "Ne", "Fe", "Au", "Xe", "Ti", "Ar"][variant % 8]
                : String(Array("ABCDEFGHIJKLMNOPQRSTUVWXYZ")[variant % 26])
            let label = Text(verbatim: glyph).font(.system(size: 18, weight: .black, design: .rounded))
                .foregroundColor(pigment(light))
            board.c.draw(label, at: CGPoint(x: 60, y: 91))
        } else if step == "verify" || step == "review" || pose.happy {
            board.stroke(join((50,90),(57,96),(70,85)), aqua, 4)
        } else if style == .console || step == "execute" {
            board.stroke(join((47,86),(53,91),(47,96)), aqua, 3)
            board.stroke(join((59,96),(68 + pose.beat * 5,96)), light, 3)
        } else {
            for i in 0..<5 {
                let x = 46 + CGFloat(i) * 7
                let amplitude = 2 + abs(sin(CGFloat(i) * 1.2 + pose.phase)) * 5
                board.stroke(join((x,91-amplitude),(x,91+amplitude)), aqua, 3)
            }
        }
        for side in [board, board.mirror] {
            side.oval(29, 91, 19, 17, light, hi, ink, 2.2)
            side.faded(0.8).oval(27, 88, 7, 4, 0xFFFFFF)
        }
        if pose.happy { p.star(105, 18, 8) }
        if pose.worried { p.oval(104, 60, 8, 11, 0xC8FDFF, 0x40BCEA, ink) }
    }

    private func helmet(_ h: Pen, _ hi: Int, _ lo: Int) {
        switch style {
        case .pilot:
            for side in [h, h.mirror] {
                side.fill(join((10,13),(38,24),(36,52),(15,48)), light, hi, ink, 2.2)
                side.fill(join((7,37),(25,44),(25,71),(10,61)), hi, lo, ink, 2.2)
            }
            h.fill(join((24,30),(42,14),(78,14),(96,30),(97,61),(79,75),(41,75),(23,61)),
                   light, hi, ink, 2.6)
            h.fill(join((44,15),(50,8),(70,8),(76,15),(67,31),(53,31)), hi, lo, ink)
            h.box(55, 13, 10, 11, 3, aqua, nil, ink)
        case .rover, .console:
            let tip = CGFloat(71) + pose.beat * 6
            h.stroke(join((60,29),(tip,10)), ink, 4)
            h.oval(tip, 10, 13, 13, light, lo, ink, 2)
            for side in [h,h.mirror] {
                side.box(8, 36, 19, 28, 7, light, hi, ink, 2.5)
                side.stroke(join((14,45),(14,55)), ink, 3)
            }
            h.box(18, 20, 84, 55, style == .rover ? 26 : 10, hi, lo, ink, 2.6)
            if style == .console {
                for i in 0..<3 { h.oval(32 + CGFloat(i)*8, 27, 5, 5, [0xFF5867,light,aqua][i]) }
            } else { h.box(47, 24, 26, 5, 2.5, light) }
        case .element:
            h.fill(sweep(48,14,(48,39,13,41,21,63),(28,82,92,82,99,63),
                         (107,41,72,39,72,14)), 0xEDFCFF, hi, ink, 2.5)
            h.box(42, 10, 36, 11, 5, light, lo, ink, 2)
            h.oval(40, 24 - pose.beat * 5, 8, 8, aqua, nil, ink)
            h.oval(30, 13 - pose.beat * 4, 5, 5, light, nil, ink)
        case .letter:
            h.box(16, 20, 88, 55, 15, hi, lo, ink, 2.6)
            h.fill(join((24,23),(34,6),(51,19),(65,8),(79,22)), light, hi, ink, 2)
            h.stroke(join((30,28),(82,28)), light, 3)
        case .orbit:
            let ring = h.turn(-21 + pose.beat * 6, at: 60, 46)
            ring.oval(60, 46, 113, 26, 0xFFC277, nil, ink, 2)
            h.oval(60, 43, 76, 67, hi, lo, ink, 2.6)
            h.stroke(sweep(40,25,(44,19,58,16,65,18)), light, 4)
            ring.stroke(sweep(5,46,(10,63,110,63,115,46)), ink, 7)
            ring.stroke(sweep(5,46,(10,63,110,63,115,46)), light, 4)
            ring.oval(108, 40, 13, 13, aqua, lo, ink, 2)
        case .detective:
            h.oval(60, 47, 79, 59, light, hi, ink, 2.6)
            h.fill(join((27,31),(35,8),(57,13),(79,7),(93,31)), 0x626B89, ink, ink, 2)
            h.box(28, 20, 63, 9, 4, hi, lo, ink)
            h.box(10, 27, 100, 9, 4, 0x586784, ink, ink)
            h.star(76, 21, 6)
        case .DJ:
            h.stroke(sweep(19,52,(10,-5,110,-5,101,52)), ink, 11)
            h.stroke(sweep(19,52,(10,-5,110,-5,101,52)), hi, 6)
            h.oval(60, 46, 77, 62, light, hi, ink, 2.4)
            for side in [h,h.mirror] {
                side.box(10, 35, 18, 32, 8, hi, lo, ink, 2.5)
                side.stroke(join((17,46),(17,56)), light, 3)
            }
            h.stroke(join((62,29),(62,19),(71,22)), ink, 3)
            h.oval(58, 29, 10, 7, ink)
        case .prism:
            h.fill(join((15,37),(37,13),(79,13),(105,37),(83,71),(60,79),(36,72)), hi, lo, ink, 2.5)
            h.fill(join((37,14),(53,35),(16,37)), light)
            h.fill(join((43,14),(77,14),(60,33)), 0xFFFFFF, hi)
            h.fill(join((80,15),(102,36),(70,33)), 0x88F5EC)
        case .wisp, .ember:
            if style == .wisp {
                for side in [h,h.mirror] {
                    let wing = side.turn(pose.beat * 12, at: 28, 59)
                    wing.fill(sweep(30,65,(2,57,0,42,10,31),(16,44,30,38,30,65)), light, hi, ink)
                }
                h.oval(60, 47, 75, 61, light, hi, ink, 2.4)
                h.oval(60, 10, 45, 12, 0xFFDE63, nil, ink)
                h.oval(60, 10, 30, 5, light, nil, ink)
            } else {
                h.fill(sweep(75,6,(67,23,108,25,96,59),(87,86,30,82,21,59),
                             (12,40,34,36,27,19),(39,20,39,25,45,28),(44,15,61,4,75,6)),
                       0xFFE06B, 0xEC5367, ink, 2.5)
                h.fill(sweep(61,14,(48,23,66,23,51,32),(72,31,63,22,61,14)), light)
            }
        case .magnet:
            h.oval(60, 48, 76, 59, hi, lo, ink, 2.4)
            for side in [h,h.mirror] {
                side.stroke(sweep(47,25,(29,25,21,17,22,8)), ink, 16)
                side.stroke(sweep(47,25,(29,25,21,17,22,8)), 0xFF655A, 11)
                side.box(15, 4, 14, 10, 3, light, nil, ink)
                side.star(9, 42 + pose.beat * 6, 6)
            }
        }
    }

    private func eyes(_ h: Pen) {
        h.box(30, 36, 60, 29, 14.5, 0x384163, 0x18203D, ink, 2)
        for side in [h, h.mirror] {
            if pose.happy || pose.sleepy {
                let arc: CGFloat = pose.sleepy ? 6 : -8
                side.stroke(sweep(39,51,(42,51+arc,48,51+arc,51,51)), aqua, 3.7)
            } else {
                side.oval(45, 50, 8, max(2,14*pose.blink), aqua)
                if pose.worried { side.stroke(join((38,45),(48,40)), light, 2.4) }
            }
            side.oval(36, 57, 6, 3, 0xFC8EA3)
        }
        h.stroke(sweep(56,54,(58,57,62,57,64,54)), light, 1.8)
    }
}

private enum Animal {
    case lion, calf, pony, owl, fox, panda

    init(role: String, number: Int) {
        switch role {
        case "lead": self = .lion
        case "supervisor": self = .owl
        case "scout", "interpreter": self = .fox
        case "acceptor": self = .panda
        default: self = number.isMultiple(of: 2) ? .pony : .calf
        }
    }

    // Coat, shaded coat, paws, contour.
    var palette: (Int, Int, Int, Int) {
        switch self {
        case .lion: return (0xFFE595, 0xFFB74A, 0xFFD172, 0x894426)
        case .calf: return (0xFFFEF2, 0xEADACD, 0x596078, 0x43394C)
        case .pony: return (0xFFCF8F, 0xCF7747, 0x764334, 0x683626)
        case .owl: return (0xA5D4EB, 0x6284B4, 0x628BC0, 0x364563)
        case .fox: return (0xFFB957, 0xEB6229, 0x873F32, 0x79362B)
        case .panda: return (0xEB8954, 0xB04431, 0x593A3F, 0x512F35)
        }
    }
}

private enum Job {
    case notes, read, inspect, type, adjust, approve

    init(_ animal: Animal, step: String) {
        switch step {
        case "survey", "前沿调研", "inspect", "核对已完成的工作": self = .inspect
        case "screen", "评估立项", "review", "审核方案": self = .read
        case "synthesize", "汇总方向", "draft", "制定方案", "report", "总结反馈": self = .notes
        case "resolve", "协调问题", "rework", "安排返工", "reconcile", "协调分歧": self = .adjust
        case "execute", "执行方案": self = animal == .pony ? .adjust : .type
        case "verify", "测试验收": self = animal == .panda ? .approve : .inspect
        default:
            switch animal {
            case .lion: self = .notes
            case .owl: self = .read
            case .fox: self = .inspect
            case .calf: self = .type
            case .pony: self = .adjust
            case .panda: self = .approve
            }
        }
    }
}

private struct Pose {
    let state: String
    let phase: CGFloat
    let moving: Bool
    let blink: CGFloat
    var working: Bool { state == "working" }
    var sleepy: Bool { state == "skipped" }
    var worried: Bool { state == "blocked" || state == "failed" }
    var happy: Bool { state == "done" }
    var beat: CGFloat { moving ? sin(phase) : 0 }
    var tilt: CGFloat {
        switch state {
        case "working": return beat * 1.8
        case "done": return -5
        case "blocked": return 7
        case "failed": return 3
        case "skipped": return -6
        case "queued": return -2
        default: return 6
        }
    }

    init(state: String, date: Date?, number: Int) {
        self.state = state
        moving = date != nil
        let time = (date?.timeIntervalSinceReferenceDate ?? 0) + Double(number % 19) * 0.23
        phase = date == nil ? 0 : CGFloat(time.truncatingRemainder(dividingBy: 1.8)) * 2 * .pi / 1.8
        let cycle = time.truncatingRemainder(dividingBy: 3.6)
        blink = date == nil ? 1 : min(1, CGFloat(abs(cycle - 2.2)) * 10)
    }
}

// A 120-point artboard. Each joint works on a copy of the drawing transform.
private typealias Point = (CGFloat, CGFloat)
private typealias Curve = (CGFloat, CGFloat, CGFloat, CGFloat, CGFloat, CGFloat)

private func sweep(_ x: CGFloat, _ y: CGFloat, _ arcs: Curve...) -> Path {
    var path = Path()
    path.move(to: CGPoint(x: x, y: y))
    for a in arcs {
        path.addCurve(to: CGPoint(x: a.4, y: a.5),
                      control1: CGPoint(x: a.0, y: a.1), control2: CGPoint(x: a.2, y: a.3))
    }
    return path
}

private func join(_ start: Point, _ points: Point...) -> Path {
    var path = Path()
    path.move(to: CGPoint(x: start.0, y: start.1))
    for p in points { path.addLine(to: CGPoint(x: p.0, y: p.1)) }
    return path
}

private func pigment(_ rgb: Int) -> Color {
    Color(.sRGB, red: Double(rgb >> 16) / 255, green: Double((rgb >> 8) & 255) / 255,
          blue: Double(rgb & 255) / 255, opacity: 1)
}

private struct Pen {
    var c: GraphicsContext
    init(_ context: GraphicsContext) { c = context }

    func shift(_ x: CGFloat, _ y: CGFloat) -> Pen {
        var copy = self
        copy.c.translateBy(x: x, y: y)
        return copy
    }

    func turn(_ angle: CGFloat, at x: CGFloat, _ y: CGFloat) -> Pen {
        var copy = shift(x, y)
        copy.c.rotate(by: .degrees(Double(angle)))
        return copy.shift(-x, -y)
    }

    var mirror: Pen {
        var copy = shift(120, 0)
        copy.c.scaleBy(x: -1, y: 1)
        return copy
    }

    func faded(_ opacity: Double) -> Pen {
        var copy = self
        copy.c.opacity *= opacity
        return copy
    }

    func stroke(_ path: Path, _ color: Int, _ width: CGFloat = 1.7) {
        c.stroke(path, with: .color(pigment(color)),
                 style: StrokeStyle(lineWidth: width, lineCap: .round, lineJoin: .round))
    }

    func fill(_ path: Path, _ top: Int, _ bottom: Int? = nil, _ edge: Int? = nil, _ width: CGFloat = 1.7) {
        var closed = path
        closed.closeSubpath()
        if let bottom {
            let r = closed.boundingRect
            let g = Gradient(colors: [pigment(top), pigment(bottom)])
            c.fill(closed, with: .linearGradient(g, startPoint: CGPoint(x: r.midX, y: r.minY),
                                                 endPoint: CGPoint(x: r.midX, y: r.maxY)))
        } else {
            c.fill(closed, with: .color(pigment(top)))
        }
        if let edge { stroke(closed, edge, width) }
    }

    func oval(_ x: CGFloat, _ y: CGFloat, _ w: CGFloat, _ h: CGFloat, _ top: Int,
              _ bottom: Int? = nil, _ edge: Int? = nil, _ width: CGFloat = 1.7) {
        let box = CGRect(x: x - w / 2, y: y - h / 2, width: w, height: h)
        fill(Path(ellipseIn: box), top, bottom, edge, width)
    }

    func box(_ x: CGFloat, _ y: CGFloat, _ w: CGFloat, _ h: CGFloat, _ radius: CGFloat,
             _ top: Int, _ bottom: Int? = nil, _ edge: Int? = nil, _ width: CGFloat = 1.7) {
        let rect = CGRect(x: x, y: y, width: w, height: h)
        fill(Path(roundedRect: rect, cornerRadius: radius), top, bottom, edge, width)
    }

    func star(_ x: CGFloat, _ y: CGFloat, _ size: CGFloat) {
        let r = size
        let s = r * 0.34
        fill(join((x,y-r), (x+s,y-s), (x+r,y), (x+s,y+s), (x,y+r), (x-s,y+s),
                  (x-r,y), (x-s,y-s)), 0xFFF7AC, 0xFFBE36, 0xE28A2D, 1)
    }
}

private struct Portrait {
    let animal: Animal
    let pose: Pose
    let job: Job
    private var coat: Int { animal.palette.0 }
    private var shadow: Int { animal.palette.1 }
    private var paw: Int { animal.palette.2 }
    private var edge: Int { animal.palette.3 }
    private let cream = 0xFFF7E2
    private let dark = 0x352536

    func paint(_ p: Pen) {
        p.faded(0.13).oval(60, 110, 95, 12, 0x354055)
        tail(p)
        p.oval(60, 82, 66, 55, coat, shadow, edge, 2.1)
        p.oval(60, 89, 44, 37, cream, 0xF6D5BB)
        for side in [p, p.mirror] {
            let foot = side.turn(17, at: 30, 101)
            foot.oval(30, 102, 22, 23, animal == .owl ? 0xFFCF61 : paw, nil, edge, 1.9)
            foot.faded(0.34).oval(27, 97, 9, 4, 0xFFFFFF)
            foot.stroke(sweep(26, 107, (27, 106, 27, 104, 27, 103)), edge, 1.2)
        }
        p.box(33, 66, 54, 15, 7, 0x54DED0, 0x208C91, 0x305363)
        p.oval(60, 79, 10, 10, 0xFFEA87, 0xFFAC33, 0x97502D)
        p.oval(59, 77, 4, 2.5, 0xFFFDDB)

        let head = p.turn(pose.tilt, at: 60, 70)
        if animal == .lion { mane(head) }
        ears(head)
        let face = sweep(60, 16, (83, 16, 97, 28, 100, 47), (107, 69, 90, 77, 60, 77),
                         (30, 77, 13, 69, 20, 47), (23, 28, 37, 16, 60, 16))
        head.fill(face, coat, shadow, edge, 2.1)
        markings(head)
        features(head)
        if animal == .lion { crown(head) }

        switch job {
        case .notes: notes(p)
        case .read: book(p)
        case .inspect: lens(p)
        case .type: keyboard(p)
        case .adjust: wrench(p)
        case .approve: stamp(p)
        }
        if pose.happy {
            p.star(104, 20, 8)
            p.star(12, 56, 5.5)
        } else if pose.state == "blocked" {
            p.fill(sweep(101, 30, (98, 36, 91, 43, 101, 45), (111, 44, 104, 35, 101, 30)),
                   0xB7F5FF, 0x5CBBEC, 0x3887AD, 1.3)
            p.oval(99, 40, 2.5, 4, 0xFFFFFF)
        }
    }

    private func tail(_ p: Pen) {
        let t = p.turn(-pose.beat * 5, at: 31, 92)
        switch animal {
        case .fox:
            t.fill(sweep(36, 100, (3, 107, -2, 79, 11, 61), (16, 78, 40, 66, 36, 100)),
                   0xFFAC49, 0xDA4925, edge, 2)
            t.fill(sweep(11, 64, (13, 69, 18, 71, 23, 73), (16, 76, 20, 77, 17, 82),
                         (13, 77, 10, 86, 5, 83), (5, 77, 7, 69, 11, 64)), cream)
        case .panda:
            let stripe = sweep(33, 95, (13, 99, 8, 88, 12, 76))
            t.stroke(stripe, edge, 21)
            t.stroke(stripe, 0xCE573C, 17)
            t.stroke(sweep(20, 85, (19, 88, 15, 91, 12, 92)), 0xFFBD73, 6)
            t.stroke(sweep(24, 90, (22, 93, 21, 98, 21, 100)), 0xFFBD73, 5)
            t.oval(12, 76, 16, 15, 0x713D35)
        case .pony:
            t.fill(sweep(35, 87, (8, 84, 24, 64, 5, 64), (10, 69, 1, 87, 14, 96),
                         (20, 101, 34, 99, 35, 87)), 0xA45839, edge, edge)
            t.stroke(sweep(11, 77, (11, 82, 13, 89, 19, 91)), 0xDC8655, 2)
        case .calf, .lion:
            let curl = sweep(34, 91, (13, 107, 7, 90, 11, 78))
            t.stroke(curl, edge, 5.5)
            t.stroke(curl, coat, 2.4)
            t.fill(sweep(11, 81, (1, 80, 4, 69, 14, 66), (14, 72, 21, 76, 11, 81)),
                   animal == .lion ? 0xF98027 : 0x65647F, edge, edge)
        case .owl: break
        }
    }

    private func mane(_ p: Pen) {
        let ring = sweep(60, 12, (69, 4, 80, 9, 82, 16), (97, 11, 103, 25, 99, 31),
                         (112, 32, 115, 46, 108, 53), (115, 63, 105, 74, 96, 73),
                         (93, 85, 79, 88, 72, 81), (67, 86, 53, 86, 48, 81),
                         (39, 88, 26, 84, 24, 73), (13, 75, 5, 63, 12, 53),
                         (5, 44, 9, 33, 21, 31), (15, 21, 27, 11, 38, 16),
                         (41, 8, 53, 5, 60, 12))
        p.fill(ring, 0xFFB63F, 0xD65A24, 0x853F2A, 2)
        p.stroke(sweep(14, 46, (13, 41, 16, 38, 19, 37)), 0xFFDA78, 3)
    }

    private func ears(_ p: Pen) {
        for index in 0...1 {
            let side = index == 0 ? p : p.mirror
            let offset = index == 0 ? 0.0 : 0.9
            let flick = pose.moving ? 6 * sin(pose.phase + CGFloat(offset)) : 0
            let angle: CGFloat = pose.worried ? -14 : (pose.sleepy ? -9 : flick)
            let ear = side.turn(angle, at: 32, 31)
            switch animal {
            case .lion, .panda:
                let panda = animal == .panda
                ear.oval(27, 25, 27, 28, panda ? cream : coat, panda ? 0xF8D5AB : shadow, edge, 2)
                ear.oval(27, 25, 16, 17, panda ? 0x66363A : 0xCB6943, 0xF6A07B)
            case .calf:
                side.fill(sweep(30, 27, (23, 23, 25, 13, 30, 9), (33, 19, 43, 13, 41, 24)),
                          0xFFE490, 0xE7AB63, edge)
                ear.fill(sweep(34, 28, (23, 20, 12, 24, 5, 28), (6, 40, 23, 44, 34, 32)),
                         0x645C70, 0x383346, edge, 2)
                ear.fill(sweep(30, 31, (22, 26, 14, 29, 10, 31), (15, 39, 23, 37, 30, 31)),
                         0xF39891, 0xFFBAAC)
            case .pony:
                ear.fill(sweep(25, 37, (18, 28, 18, 7, 22, 5), (30, 5, 42, 24, 39, 29)),
                         coat, shadow, edge, 2)
                ear.fill(sweep(28, 30, (23, 26, 22, 15, 24, 12), (29, 15, 34, 24, 33, 28)), 0xBC6349)
            case .owl:
                ear.fill(sweep(27, 43, (18, 34, 24, 24, 15, 13), (23, 13, 47, 14, 51, 29)),
                         0x739BC6, 0x446896, edge, 2)
                ear.stroke(sweep(24, 19, (29, 20, 34, 23, 35, 26)), 0xC4E2E7, 2)
            case .fox:
                ear.fill(sweep(20, 46, (15, 29, 15, 9, 19, 6), (23, 4, 44, 16, 49, 27)),
                         edge, 0xE5622A, edge, 2)
                ear.fill(sweep(24, 38, (22, 30, 20, 17, 22, 15), (27, 16, 37, 23, 40, 30)),
                         0xFFAAA0, cream)
            }
        }
    }

    private func markings(_ p: Pen) {
        switch animal {
        case .lion:
            for side in [p,p.mirror] {
                side.fill(sweep(58, 53, (38, 54, 38, 72, 54, 72), (61, 72, 66, 57, 58, 53)), cream)
            }
            p.oval(60, 65, 20, 17, cream)
            p.stroke(sweep(38, 29, (41, 26, 45, 25, 47, 25)), 0xFFF3B9, 3)
        case .calf:
            p.fill(sweep(24, 41, (27, 29, 35, 24, 46, 21), (56, 25, 51, 35, 48, 42),
                         (46, 59, 23, 62, 24, 41)), 0x686A83, 0x434462)
            p.fill(sweep(71, 18, (87, 22, 93, 31, 96, 39), (78, 43, 72, 29, 71, 18)),
                   0x57536B, 0x48435F)
            p.fill(sweep(44, 23, (43, 14, 50, 10, 55, 12), (60, 5, 68, 12, 68, 14),
                         (74, 12, 79, 19, 75, 23), (71, 28, 64, 21, 60, 25),
                         (57, 21, 44, 30, 44, 23)), 0xFFFDF1, 0xF4E4D7, edge)
        case .pony:
            p.fill(sweep(52, 26, (63, 34, 53, 45, 49, 57), (53, 67, 67, 64, 71, 59),
                         (64, 48, 63, 34, 73, 23)), cream)
            p.fill(sweep(31, 32, (28, 11, 55, 8, 67, 14), (77, 10, 88, 19, 88, 30),
                         (79, 24, 70, 34, 63, 32), (65, 30, 65, 27, 65, 26),
                         (56, 32, 45, 39, 36, 34), (40, 33, 42, 30, 42, 27),
                         (38, 28, 34, 30, 31, 32)), 0xA95A36, 0x643123, edge, 2)
            p.stroke(sweep(40, 22, (44, 18, 50, 16, 58, 17)), 0xE59860, 2.6)
            p.stroke(sweep(49, 30, (57, 27, 58, 23, 62, 22)), 0xBD6F46, 1.8)
        case .owl:
            for side in [p, p.mirror] {
                side.fill(sweep(60, 39, (40, 13, 13, 42, 25, 60), (30, 69, 45, 72, 61, 74)),
                          0xFFFFF5, 0xFAE1BC)
                side.oval(42, 49, 23, 25, 0xFFD579, 0xEAA040, edge, 1.4)
                side.stroke(sweep(45, 23, (47, 23, 49, 25, 50, 27)), 0xE6F8FD, 2.5)
            }
            p.fill(join((56, 22),(60, 30),(64, 22)), 0xDDF6F9)
        case .fox:
            for side in [p,p.mirror] {
                side.fill(sweep(20, 52, (36, 46, 53, 57, 61, 60), (68, 66, 66, 74, 60, 76),
                                (35, 75, 21, 70, 20, 52)), cream, 0xFFE2BA)
                side.fill(sweep(32, 39, (33, 31, 42, 31, 45, 34), (42, 34, 36, 39, 32, 39)), cream)
            }
            p.oval(60, 62, 19, 18, cream)
        case .panda:
            for side in [p,p.mirror] {
                side.fill(sweep(23, 43, (19, 62, 29, 75, 61, 75), (61, 65, 48, 63, 43, 61),
                                (29, 58, 31, 46, 23, 43)), cream)
                side.fill(sweep(29, 60, (29, 50, 33, 41, 44, 42), (54, 43, 54, 54, 49, 58),
                                (42, 61, 37, 61, 29, 60)), 0x7F3A33)
                side.turn(-22, at: 41, 32).oval(41, 32, 15, 8, cream)
            }
            p.oval(60, 64, 30, 22, cream)
        }
    }

    private func features(_ p: Pen) {
        for index in 0...1 {
            let side = index == 0 ? p : p.mirror
            let pale = animal == .calf && index == 0
            let eyebrow = pale ? cream : edge
            if pose.worried {
                side.stroke(sweep(34, 40, (39, 40, 42, 38, 45, 35)), eyebrow, 2)
            } else if animal != .fox && animal != .owl && animal != .panda {
                let brow = side.shift(0, pose.state == "queued" && index == 1 ? -2.5 : 0)
                brow.stroke(sweep(37, 39, (39, 37, 43, 37, 45, 38)), eyebrow, 1.9)
            }
            let x: CGFloat = animal == .pony ? 40 : 42
            let y: CGFloat = animal == .owl ? 49 : 48.5
            let eye = side.shift(x, y)
            if pose.happy {
                eye.stroke(sweep(-6, 1, (-5, -6, 4, -6, 6, 1)), dark, 3.2)
            } else if pose.sleepy || pose.blink < 0.28 {
                eye.stroke(sweep(-6, 0, (-4, 4, 4, 4, 6, 0)), dark, 2.6)
            } else {
                let look = pose.working ? pose.beat * (index == 0 ? 1.5 : -1.5) : 0
                let down: CGFloat = pose.working ? 1.5 : (pose.state == "queued" ? -1.5 : 0)
                let pupil = eye.shift(look, down)
                let w: CGFloat = animal == .owl ? 16 : 11.5
                let h = (w + 2) * pose.blink
                pupil.oval(0, 0, w, h, 0x281D32, 0x61383D, pale ? cream : dark, 1)
                pupil.oval(-1.9, -h * 0.21, 4.3, 4.3 * pose.blink, 0xFFFFFF)
                pupil.oval(2, h * 0.15, 1.8, 1.8, 0xFFE6CB)
            }
            let cheek = side.shift(30, 58.5)
            cheek.faded(0.54).oval(0, 0, 13, 6, 0xF87875)
            cheek.stroke(join((-3,1),(-2,-1)), 0xFFE8BF, 1.2)
            cheek.stroke(join((0,1),(1,-1)), 0xFFE8BF, 1.2)
        }

        let hoofed = animal == .pony || animal == .calf
        if hoofed {
            let pink = animal == .calf
            p.oval(60, 63, pink ? 42 : 39, 22, pink ? 0xFFCEC0 : 0xFFF0CA,
                   pink ? 0xFFA49E : 0xF0C087, pink ? 0xB86363 : 0xAE6644, 1.4)
            for side in [p,p.mirror] {
                side.turn(-18, at: 50, 61).oval(50, 61, 4.2, 5.5, pink ? 0x984850 : 0x8F4D39)
            }
            p.oval(55, 56, 8, 2.4, 0xFFF6E8)
        } else if animal == .owl {
            p.fill(sweep(54, 57, (55, 52, 65, 52, 66, 57), (65, 62, 61, 66, 60, 66),
                         (59, 66, 55, 62, 54, 57)), 0xFFE478, 0xF28B32, 0x75442C, 1.4)
            p.oval(59, 56, 4, 1.8, cream)
        } else {
            p.fill(sweep(54, 58, (54, 54, 66, 54, 66, 58), (66, 61, 62, 64, 60, 64),
                         (58, 64, 54, 61, 54, 58)), 0x57313A, 0x302333)
            p.oval(58, 57.5, 4, 1.9, 0xFFD6B8)
            if animal == .lion {
                for side in [p,p.mirror] {
                    side.oval(48, 62, 1.9, 1.9, 0xC68B60)
                    side.oval(51, 65, 1.7, 1.7, 0xC68B60)
                }
            }
        }
        if animal != .owl {
            let lip = p.shift(0, hoofed ? 0.5 : -0.5)
            if pose.happy {
                lip.fill(sweep(54, 65, (58, 66, 62, 66, 66, 65), (65, 74, 55, 74, 54, 65)), dark)
                lip.oval(60, 69, 7.3, 3.7, 0xFE8C8A)
            } else if pose.worried {
                lip.stroke(sweep(56, 68, (57, 65, 63, 65, 64, 68)), dark, 1.9)
            } else if pose.sleepy || pose.state == "unknown" {
                lip.oval(60, 67, 4, 4.7, dark)
            } else {
                lip.stroke(sweep(54, 65, (56, 69.5, 64, 69.5, 66, 65)), dark, 1.9)
            }
        }
        if animal == .panda {
            p.stroke(sweep(54, 48, (57, 45, 63, 45, 66, 48)), 0x293548, 2.4)
            for side in [p,p.mirror] {
                side.stroke(join((22,44),(28,46)), 0x293548, 2.5)
                side.faded(0.13).oval(41, 49, 26, 25, 0x92E8F5)
                side.stroke(Path(ellipseIn: CGRect(x: 28, y: 36, width: 26, height: 25)), 0x252D41, 2.6)
                side.stroke(sweep(32, 44, (33, 42, 35, 41, 37, 40)), 0xFFF9D9, 1.8)
            }
        }
        if pose.state == "failed" {
            p.fill(sweep(82, 55, (79, 59, 76, 65, 82, 66), (88, 65, 85, 59, 82, 55)),
                   0xC5FBFF, 0x55BDE3, 0x477B97, 1.2)
        }
    }

    private func crown(_ p: Pen) {
        let hat = p.turn(-6 - pose.beat * 2, at: 60, 20)
        hat.fill(join((43, 8),(52,13),(60,4),(68,13),(77,8),(73,23),(47,23)),
                 0xFFF591, 0xFFB229, 0x9A5121, 1.9)
        hat.box(46, 19, 28, 5, 2, 0xFFF494, 0xFFBD34, 0xAD6020, 1.2)
        for x: CGFloat in [43, 60, 77] {
            hat.oval(x, x == 60 ? 4 : 8, 4.5, 4.5, 0xFFFABB, 0xFFD351, 0xA45E2A, 1.1)
        }
        hat.fill(join((60,11),(64,16),(60,20),(56,16)), 0xFF9470, 0xDC3546, 0xBE5532, 1)
    }

    // Two anchored shoulders. The bent elbow follows the wrist, so the
    // forearms actually reach their keys and tools without moving the feet.
    private func arm(_ p: Pen, right: Bool, hand: Point) {
        let shoulder: CGFloat = right ? 89 : 31
        let elbow: CGFloat = right ? 98 : 22
        let bend = 90 + (hand.1 - 88) * 0.54
        let line = sweep(shoulder, 79, (elbow, bend, (elbow + hand.0) / 2, hand.1 + 5, hand.0, hand.1))
        p.stroke(line, edge, 17.5)
        p.stroke(line, animal == .panda ? paw : coat, 13.7)
    }

    private func hand(_ p: Pen, at point: Point) {
        let h = p.shift(point.0, point.1)
        h.oval(0, 0, 16.8, 14.5, animal == .owl ? 0x95BCD8 : paw, nil, edge, 1.7)
        h.faded(0.35).oval(-2.5, -3.3, 7, 2.7, 0xFFFFFF)
        h.stroke(join((-2.5,6),(-2.4,4)), edge, 1.2)
        h.stroke(join((1.5,6),(1.5,4)), edge, 1.2)
    }

    private func paper(_ p: Pen) {
        p.box(34, 91, 54, 22, 4, 0xB4D9E4, 0x8AB3CD, 0x3C536E)
        p.box(34, 88, 54, 22, 4, 0xFFFEF7, 0xFFF2D6, 0x53667B)
        p.stroke(join((41,95),(60,95)), 0x7B9BB1, 2)
        p.stroke(join((41,100),(55,100)), 0x9AB8C9, 1.7)
        p.stroke(join((41,105),(48,105)), 0x9AB8C9, 1.7)
    }

    private func notes(_ p: Pen) {
        let x: CGFloat = pose.moving ? 68 + pose.beat * 7 : 73
        let y: CGFloat = pose.working ? 100 + 2.3 * sin(pose.phase * 5) : 92
        let angle: CGFloat = 30 + pose.beat * 7
        let radians = angle * .pi / 180
        let wrist: Point = (x + 14 * sin(radians), y - 14 * cos(radians))
        let left: Point = (39, 89)
        arm(p, right: false, hand: left)
        arm(p, right: true, hand: wrist)
        paper(p)
        p.stroke(sweep(57, 104, (63, 102, 64, 98, x, y)), 0x258BB9, 1.8)
        let pen = p.shift(x, y).turn(angle, at: 0, 0)
        pen.fill(join((-4,-10),(0,0),(4,-10)), 0xFFDEAB, 0xFFE8BB, 0x745043, 1.6)
        pen.box(-4, -35, 8, 26, 2, 0xFFD865, 0xE89724, 0x7E472C)
        pen.box(-4, -37, 8, 7, 2, 0xFFB7B0, 0xFA7572, 0x81403A, 1.4)
        pen.box(-4, -30, 8, 4, 1, 0xBFF8F3, 0x469DAF, 0x415970, 1.1)
        pen.stroke(join((-1,-24),(-1,-14)), 0xFFF6BB, 1.3)
        hand(p, at: left)
        hand(p, at: wrist)
    }

    private func book(_ p: Pen) {
        let a: Point = (34, 97)
        let b: Point = (86, 96 - 3 * pose.beat)
        arm(p, right: false, hand: a)
        arm(p, right: true, hand: b)
        for side in [p,p.mirror] {
            side.fill(join((29,83),(60,88),(60,114),(29,109)), 0x5FCAD9, 0x3182A8, 0x364260, 1.9)
            side.fill(sweep(33, 80, (44, 79, 52, 81, 60, 86), (60, 92, 60, 103, 60, 110),
                            (52, 106, 42, 105, 33, 105)), 0xFFFEF4, 0xF6DDAC, 0x815C3D, 1.3)
            for y: CGFloat in [88, 94, 100] {
                side.stroke(sweep(40, y, (45,y,50,y+1,55,y+3)), 0xB39472, 1.4)
            }
        }
        p.stroke(join((60,87),(60,110)), 0x7B4D37, 1.5)
        if pose.moving {
            let turn = min(1, max(0, (pose.phase - 1) / 3.3))
            let angle = turn * CGFloat.pi
            let x = 60 + 26 * cos(angle)
            let y = 80 - 9 * sin(angle)
            let sheet = sweep(60, 86, (60, 84, x, y-1, x, y), (x, y+5, x, y+19, x, y+24),
                              (x, y+24, 60, 107, 60, 110))
            p.fill(sheet, 0xFFFFF6, 0xF5D9A4, 0xA57348, 1.1)
        }
        hand(p, at: a)
        hand(p, at: b)
    }

    private func lens(_ p: Pen) {
        let lift: CGFloat = pose.moving ? (1 + pose.beat) / 2 : (pose.working ? 0.8 : 0)
        let x: CGFloat = 94 - 16 * lift
        let y: CGFloat = 72 - 22 * lift
        let right: Point = (x + 7.5, y + 24)
        let left: Point = (40, 94)
        arm(p, right: false, hand: left)
        arm(p, right: true, hand: right)
        let map = p.turn(-8, at: 53, 96)
        map.fill(join((32,85),(47,82),(59,86),(73,83),(73,107),(59,110),(47,106),(32,109)),
                 0xFFFFDF, 0xFFDEA7, 0x805236)
        map.fill(join((47,83),(59,87),(59,109),(47,105)), 0xF0C893)
        map.stroke(sweep(39, 101, (47, 93, 51, 104, 56, 96), (58, 91, 61, 97, 66, 91)), 0x429DA3, 2.3)
        map.oval(66, 91, 6, 6, 0xFF725B, nil, 0xB94A37, 1.2)
        hand(p, at: left)
        let lens = p.shift(x, y)
        let handle = lens.turn(-17, at: 0, 0)
        handle.box(-4.5, 13, 9, 20, 3.5, 0x73D8C7, 0x24657D, 0x203F58, 2)
        handle.box(-5, 15, 10, 4, 1.5, 0xFFCF57, nil, 0x764929, 1.3)
        let ring = Path(ellipseIn: CGRect(x: -15, y: -15, width: 30, height: 30))
        lens.faded(0.32).fill(ring, 0xD6FAFF, 0x66D6FF)
        lens.stroke(ring, 0x243E5A, 5.5)
        lens.stroke(ring, 0x59CACB, 2.3)
        lens.stroke(sweep(-10, -2, (-10,-6,-6,-9,-3,-10)), 0xFFFFFF, 2.6)
        lens.oval(8, 5, 3, 3, 0xFFFFFF)
        hand(p, at: right)
    }

    private func keyboard(_ p: Pen) {
        let strike = pose.moving ? sin(pose.phase * 3) : 0
        let left: Point = (42 + pose.beat * 4, 93 + 5 * strike)
        let right: Point = (78 - pose.beat * 4, 93 - 5 * strike)
        arm(p, right: false, hand: left)
        arm(p, right: true, hand: right)
        p.box(27, 92, 66, 22, 5, 0x83A4CB, 0x637DA5, 0x384A67, 2)
        p.box(27, 89, 66, 21, 5, 0xC3E9F9, 0x8CBEDE, 0x384A67, 1.5)
        for row in 0...1 {
            for i in 0...7 {
                let x = CGFloat(i) * 7.3 + 31.5
                let y = CGFloat(row) * 5.3 + 92
                let pressed = row == 1 && ((i == 1 && strike > 0.4) || (i == 6 && strike < -0.4))
                p.box(x,y + (pressed ? 1 : 0),5.9,4.1,1.2,
                      pressed ? 0xFFBA4C : 0xF9FDFF, nil, 0x52799F, 0.8)
            }
        }
        p.box(44, 103, 32, 4.5, 1.5, 0xFFFFF4, nil, 0x457896, 1)
        for side in [p, p.mirror] { side.box(32,103,9,4.5,1.5,0x55D9C9,nil,0x406F8B,1) }
        hand(p, at: left)
        hand(p, at: right)
    }

    private func wrench(_ p: Pen) {
        let degrees: CGFloat = pose.working ? 33 + 19 * pose.beat : 51
        let radians = degrees * .pi / 180
        let right: Point = (65 + 24 * sin(radians), 99 - 24 * cos(radians))
        let left: Point = (38, 92)
        arm(p, right: false, hand: left)
        arm(p, right: true, hand: right)
        p.box(33, 89, 51, 23, 6, 0x5ED9C6, 0x299795, 0x334960, 2)
        p.box(38, 101, 14, 5, 2.5, 0x225965)
        p.oval(42, 103.5, 3, 3, 0xFFFF89)
        let tool = p.turn(degrees, at: 65, 99)
        tool.box(60, 64, 10, 34, 5, 0xF3FBFB, 0x85AEC8, 0x384762, 2)
        tool.box(60, 62, 10, 16, 4, 0xFFDD68, 0xEF8F39, 0x80582F, 1.5)
        tool.oval(65, 99, 21, 21, 0xF5FFFF, 0x97B8CF, 0x344C63, 2)
        tool.fill(join((58,99),(61,93.5),(69,93.5),(72,99),(69,104.5),(61,104.5)),
                  0x6D91A9, 0x456787, 0x304361, 1.3)
        tool.stroke(join((62,98),(68,98)), 0xBDDEEE, 1.7)
        hand(p, at: left)
        hand(p, at: right)
    }

    private func stamp(_ p: Pen) {
        let press: CGFloat = pose.moving ? max(0, -cos(pose.phase)) : 0
        let y: CGFloat = pose.working ? 88 + press * 15 : 96
        let right: Point = (83, y - 13)
        let left: Point = (37, 92)
        arm(p, right: false, hand: left)
        arm(p, right: true, hand: right)
        paper(p)
        let printed = p.faded(pose.working && pose.phase < 2.7 ? 0.15 : 1)
        printed.stroke(Path(ellipseIn: CGRect(x: 66, y: 96, width: 15, height: 12)), 0xE24E51, 1.8)
        printed.stroke(join((70,102),(73,104),(77,99)), 0xE24E51, 1.8)
        let seal = p.shift(73, y)
        seal.box(-5, -20, 10, 16, 3, 0x9E4B3D, 0x6F3834, 0x543239)
        seal.oval(0,-20,19,17,0xFF8B77,0xCC3C3E,0x742D36,1.8)
        seal.oval(-3,-24,6,3,0xFFDAC5)
        seal.box(-11, -7, 22, 7, 2.5, 0xFFEC94, 0xF3AB3D, 0x6A4533, 1.6)
        seal.box(-10, -2, 20, 3, 1.2, 0xB5394B)
        hand(p, at: left)
        hand(p, at: right)
        if press > 0.86 { p.star(92, 104, 5) }
    }
}

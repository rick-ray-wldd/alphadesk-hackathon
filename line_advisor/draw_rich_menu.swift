import AppKit

let arguments = CommandLine.arguments
guard arguments.count == 3 else { fatalError("Usage: swift draw_rich_menu.swift menu.json menu.png") }
let data = try Data(contentsOf: URL(fileURLWithPath: arguments[1]))
struct Menu: Decodable {
    struct Size: Decodable { let width: Int; let height: Int }
    struct Area: Decodable {
        struct Bounds: Decodable { let x: Int; let y: Int; let width: Int; let height: Int }
        struct Action: Decodable { let label: String }
        let bounds: Bounds
        let action: Action
    }
    let size: Size
    let areas: [Area]
}
let menu = try JSONDecoder().decode(Menu.self, from: data)
guard let colorSpace = CGColorSpace(name: CGColorSpace.sRGB), let pixels = CGContext(
    data: nil, width: menu.size.width, height: menu.size.height, bitsPerComponent: 8,
    bytesPerRow: menu.size.width * 4, space: colorSpace,
    bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
) else { fatalError("Cannot create menu bitmap") }

let backgrounds = [
    NSColor(srgbRed: 0.08, green: 0.23, blue: 0.19, alpha: 1),
    NSColor(srgbRed: 0.13, green: 0.30, blue: 0.24, alpha: 1),
    NSColor(srgbRed: 0.17, green: 0.36, blue: 0.28, alpha: 1)
]
NSGraphicsContext.saveGraphicsState()
NSGraphicsContext.current = NSGraphicsContext(cgContext: pixels, flipped: false)
for (index, area) in menu.areas.enumerated() {
    let bounds = area.bounds
    let rect = NSRect(x: bounds.x, y: menu.size.height - bounds.y - bounds.height,
                      width: bounds.width, height: bounds.height)
    backgrounds[index % backgrounds.count].setFill()
    NSBezierPath(rect: rect).fill()
    NSColor(srgbRed: 0.66, green: 0.81, blue: 0.68, alpha: 1).setFill()
    NSBezierPath(roundedRect: NSRect(x: rect.midX - 25, y: rect.midY + 120, width: 50, height: 10), xRadius: 5, yRadius: 5).fill()
    let style: [NSAttributedString.Key: Any] = [
        .font: NSFont.systemFont(ofSize: 116, weight: .semibold),
        .foregroundColor: NSColor.white
    ]
    let label = NSAttributedString(string: area.action.label, attributes: style)
    let size = label.size()
    label.draw(at: NSPoint(x: rect.midX - size.width / 2, y: rect.midY - size.height / 2))
}
NSGraphicsContext.restoreGraphicsState()
guard let image = pixels.makeImage(),
      let png = NSBitmapImageRep(cgImage: image).representation(using: .png, properties: [:]) else {
    fatalError("Cannot encode menu PNG")
}
try png.write(to: URL(fileURLWithPath: arguments[2]), options: [.atomic])

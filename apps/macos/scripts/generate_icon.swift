#!/usr/bin/env swift
import AppKit
import Foundation

let args = CommandLine.arguments
let outputPath = args.count > 1 ? args[1] : "apps/macos/Resources/AppIcon.icns"
let outputURL = URL(fileURLWithPath: outputPath)
let fm = FileManager.default

func color(_ hex: UInt32, alpha: CGFloat = 1.0) -> NSColor {
    let r = CGFloat((hex >> 16) & 0xFF) / 255.0
    let g = CGFloat((hex >> 8) & 0xFF) / 255.0
    let b = CGFloat(hex & 0xFF) / 255.0
    return NSColor(srgbRed: r, green: g, blue: b, alpha: alpha)
}

func renderMasterIcon(size: CGFloat = 1024) -> NSBitmapImageRep {
    let rep = NSBitmapImageRep(
        bitmapDataPlanes: nil,
        pixelsWide: Int(size),
        pixelsHigh: Int(size),
        bitsPerSample: 8,
        samplesPerPixel: 4,
        hasAlpha: true,
        isPlanar: false,
        colorSpaceName: .deviceRGB,
        bytesPerRow: 0,
        bitsPerPixel: 0
    )!
    rep.size = NSSize(width: size, height: size)

    NSGraphicsContext.saveGraphicsState()
    let ctx = NSGraphicsContext(bitmapImageRep: rep)!
    NSGraphicsContext.current = ctx
    let cg = ctx.cgContext

    // Clear canvas
    cg.clear(CGRect(x: 0, y: 0, width: size, height: size))

    // Apple macOS squircle geometry: 824x824 centered in 1024x1024, cornerRadius ~185
    let inset: CGFloat = 100
    let cardRect = CGRect(x: inset, y: inset, width: size - inset * 2, height: size - inset * 2)
    let cornerRadius: CGFloat = 185
    let squircle = CGPath(roundedRect: cardRect, cornerWidth: cornerRadius, cornerHeight: cornerRadius, transform: nil)

    // Soft outer drop shadow
    cg.saveGState()
    cg.setShadow(offset: CGSize(width: 0, height: -14), blur: 32, color: NSColor.black.withAlphaComponent(0.42).cgColor)
    cg.setFillColor(color(0x0B1020).cgColor)
    cg.addPath(squircle)
    cg.fillPath()
    cg.restoreGState()

    // Clip to squircle for interior artwork
    cg.saveGState()
    cg.addPath(squircle)
    cg.clip()

    // Deep midnight-indigo gradient surface
    let bgColors = [color(0x0B1020).cgColor, color(0x1E1B4B).cgColor, color(0x312E81).cgColor] as CFArray
    let bgGradient = CGGradient(colorsSpace: CGColorSpaceCreateDeviceRGB(), colors: bgColors, locations: [0.0, 0.55, 1.0])!
    cg.drawLinearGradient(
        bgGradient,
        start: CGPoint(x: cardRect.minX, y: cardRect.maxY),
        end: CGPoint(x: cardRect.maxX, y: cardRect.minY),
        options: []
    )

    // Subtle radial neural glow in center
    let glowColors = [color(0x6366F1, alpha: 0.34).cgColor, color(0x38BDF8, alpha: 0.08).cgColor, NSColor.clear.cgColor] as CFArray
    let glowGradient = CGGradient(colorsSpace: CGColorSpaceCreateDeviceRGB(), colors: glowColors, locations: [0.0, 0.48, 1.0])!
    cg.drawRadialGradient(
        glowGradient,
        startCenter: CGPoint(x: size / 2, y: size / 2 + 20),
        startRadius: 10,
        endCenter: CGPoint(x: size / 2, y: size / 2 + 20),
        endRadius: 360,
        options: []
    )

    // Crisp 1.5px inner top rim highlight
    cg.saveGState()
    let rimRect = cardRect.insetBy(dx: 1.5, dy: 1.5)
    let rimPath = CGPath(roundedRect: rimRect, cornerWidth: cornerRadius - 1.5, cornerHeight: cornerRadius - 1.5, transform: nil)
    cg.addPath(rimPath)
    cg.setStrokeColor(NSColor.white.withAlphaComponent(0.16).cgColor)
    cg.setLineWidth(3.0)
    cg.strokePath()
    cg.restoreGState()

    // Geometric "x" synaptic constellation emblem
    let cx = size / 2
    let cy = size / 2
    let arm: CGFloat = 195
    let strokeWidth: CGFloat = 68

    func drawGradientStroke(from p1: CGPoint, to p2: CGPoint, startHex: UInt32, endHex: UInt32) {
        cg.saveGState()
        let line = CGMutablePath()
        line.move(to: p1)
        line.addLine(to: p2)
        let stroked = line.copy(strokingWithWidth: strokeWidth, lineCap: .round, lineJoin: .round, miterLimit: 10)
        cg.addPath(stroked)
        cg.clip()

        let gradColors = [color(startHex).cgColor, color(endHex).cgColor] as CFArray
        let grad = CGGradient(colorsSpace: CGColorSpaceCreateDeviceRGB(), colors: gradColors, locations: [0.0, 1.0])!
        cg.drawLinearGradient(grad, start: p1, end: p2, options: [])
        cg.restoreGState()
    }

    // Stroke 1: Top-left to bottom-right (Cyan-blue -> Indigo)
    let tl = CGPoint(x: cx - arm, y: cy + arm)
    let br = CGPoint(x: cx + arm, y: cy - arm)
    drawGradientStroke(from: tl, to: br, startHex: 0x38BDF8, endHex: 0x818CF8)

    // Stroke 2: Bottom-left to top-right (Violet -> Rose)
    let bl = CGPoint(x: cx - arm, y: cy - arm)
    let tr = CGPoint(x: cx + arm, y: cy + arm)
    drawGradientStroke(from: bl, to: tr, startHex: 0xA855F7, endHex: 0xF472B6)

    // Luminous central nexus node
    let nexusGlowColors = [NSColor.white.withAlphaComponent(0.95).cgColor, color(0x38BDF8, alpha: 0.35).cgColor, NSColor.clear.cgColor] as CFArray
    let nexusGlow = CGGradient(colorsSpace: CGColorSpaceCreateDeviceRGB(), colors: nexusGlowColors, locations: [0.0, 0.45, 1.0])!
    cg.drawRadialGradient(
        nexusGlow,
        startCenter: CGPoint(x: cx, y: cy),
        startRadius: 4,
        endCenter: CGPoint(x: cx, y: cy),
        endRadius: 92,
        options: []
    )
    cg.setFillColor(NSColor.white.cgColor)
    cg.fillEllipse(in: CGRect(x: cx - 28, y: cy - 28, width: 56, height: 56))

    // 4 orbital synaptic terminal nodes
    let nodes: [(CGPoint, UInt32)] = [
        (tl, 0xE0F2FE),
        (tr, 0xFCE7F3),
        (bl, 0xF3E8FF),
        (br, 0xE0E7FF),
    ]
    for (pt, hex) in nodes {
        cg.setFillColor(color(hex).cgColor)
        cg.fillEllipse(in: CGRect(x: pt.x - 16, y: pt.y - 16, width: 32, height: 32))
    }

    cg.restoreGState()
    NSGraphicsContext.restoreGraphicsState()
    return rep
}

func savePNG(_ rep: NSBitmapImageRep, pixelSize: Int, to url: URL) throws {
    guard let srcCG = rep.cgImage else {
        throw NSError(domain: "generate_icon", code: 1, userInfo: [NSLocalizedDescriptionKey: "Missing CGImage"])
    }
    guard let cg = CGContext(
        data: nil,
        width: pixelSize,
        height: pixelSize,
        bitsPerComponent: 8,
        bytesPerRow: 0,
        space: CGColorSpaceCreateDeviceRGB(),
        bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
    ) else {
        throw NSError(domain: "generate_icon", code: 2, userInfo: [NSLocalizedDescriptionKey: "Failed to create CGContext"])
    }
    cg.interpolationQuality = .high
    cg.draw(srcCG, in: CGRect(x: 0, y: 0, width: pixelSize, height: pixelSize))
    guard let outCG = cg.makeImage() else {
        throw NSError(domain: "generate_icon", code: 3, userInfo: [NSLocalizedDescriptionKey: "Failed to make CGImage"])
    }
    let outRep = NSBitmapImageRep(cgImage: outCG)
    outRep.size = NSSize(width: pixelSize, height: pixelSize)
    guard let pngData = outRep.representation(using: .png, properties: [:]) else {
        throw NSError(domain: "generate_icon", code: 4, userInfo: [NSLocalizedDescriptionKey: "Failed to encode PNG"])
    }
    try pngData.write(to: url)
}

let master = renderMasterIcon(size: 1024)
let tmpRoot = URL(fileURLWithPath: "/tmp").appendingPathComponent("xbrain-iconset-\(UUID().uuidString)")
let iconsetDir = tmpRoot.appendingPathComponent("AppIcon.iconset")
try fm.createDirectory(at: iconsetDir, withIntermediateDirectories: true)
defer { try? fm.removeItem(at: tmpRoot) }

let specs: [(String, Int)] = [
    ("icon_16x16.png", 16),
    ("icon_16x16@2x.png", 32),
    ("icon_32x32.png", 32),
    ("icon_32x32@2x.png", 64),
    ("icon_128x128.png", 128),
    ("icon_128x128@2x.png", 256),
    ("icon_256x256.png", 256),
    ("icon_256x256@2x.png", 512),
    ("icon_512x512.png", 512),
    ("icon_512x512@2x.png", 1024),
]

for (name, px) in specs {
    try savePNG(master, pixelSize: px, to: iconsetDir.appendingPathComponent(name))
}

try fm.createDirectory(at: outputURL.deletingLastPathComponent(), withIntermediateDirectories: true)
let proc = Process()
proc.executableURL = URL(fileURLWithPath: "/usr/bin/iconutil")
proc.arguments = ["-c", "icns", iconsetDir.path, "-o", outputURL.path]
try proc.run()
proc.waitUntilExit()
if proc.terminationStatus != 0 {
    fputs("Error: iconutil failed with status \(proc.terminationStatus)\n", stderr)
    exit(1)
}
print("Generated \(outputURL.path)")

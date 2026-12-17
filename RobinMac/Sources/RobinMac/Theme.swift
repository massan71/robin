import SwiftUI
import AppKit

/// Robin's colours. The same values are in .streamlit/config.toml and in ui.py's
/// stylesheet, so the window and the page inside it read as one surface.
enum Theme {
    static let background = Color(red: 13 / 255, green: 15 / 255, blue: 20 / 255)      // #0D0F14
    static let surface = Color(red: 20 / 255, green: 23 / 255, blue: 32 / 255)         // #141720
    static let border = Color(red: 38 / 255, green: 42 / 255, blue: 54 / 255)          // #262A36
    static let accent = Color(red: 124 / 255, green: 58 / 255, blue: 237 / 255)       // #7C3AED
    static let accentText = Color(red: 201 / 255, green: 182 / 255, blue: 255 / 255)   // #C9B6FF

    static let nsBackground = NSColor(srgbRed: 13 / 255, green: 15 / 255, blue: 20 / 255, alpha: 1)
}

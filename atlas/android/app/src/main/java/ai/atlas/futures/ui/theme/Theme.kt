package ai.atlas.futures.ui.theme

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.sp

object AtlasColors {
    val Background = Color(0xFF0A0E15)
    val Surface = Color(0xFF121826)
    val SurfaceHigh = Color(0xFF1A2233)
    val Outline = Color(0xFF263044)
    val Text = Color(0xFFE5E9F0)
    val Muted = Color(0xFF8A94A8)
    val Accent = Color(0xFF3B82F6)
    val Long = Color(0xFF22C55E)
    val Short = Color(0xFFEF4444)
    val Warning = Color(0xFFF59E0B)
    val Neutral = Color(0xFF64748B)
}

private val scheme = darkColorScheme(
    primary = AtlasColors.Accent,
    onPrimary = Color.White,
    background = AtlasColors.Background,
    onBackground = AtlasColors.Text,
    surface = AtlasColors.Surface,
    onSurface = AtlasColors.Text,
    surfaceVariant = AtlasColors.SurfaceHigh,
    onSurfaceVariant = AtlasColors.Muted,
    outline = AtlasColors.Outline,
    error = AtlasColors.Short,
)

val Mono = TextStyle(fontFamily = FontFamily.Monospace, fontWeight = FontWeight.Medium, fontSize = 14.sp)

@Composable
fun AtlasTheme(content: @Composable () -> Unit) {
    MaterialTheme(colorScheme = scheme, typography = Typography(), content = content)
}

package ai.atlas.futures.ui

import ai.atlas.futures.R
import androidx.annotation.StringRes
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.AccountBalance
import androidx.compose.material.icons.filled.Bolt
import androidx.compose.material.icons.filled.CandlestickChart
import androidx.compose.material.icons.filled.Dashboard
import androidx.compose.material.icons.filled.Hub
import androidx.compose.material.icons.filled.History
import androidx.compose.material.icons.filled.Insights
import androidx.compose.material.icons.filled.Newspaper
import androidx.compose.material.icons.filled.NetworkCheck
import androidx.compose.material.icons.filled.Public
import androidx.compose.material.icons.filled.Send
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material.icons.filled.ShowChart
import androidx.compose.ui.graphics.vector.ImageVector

/** The 15 screens required by the spec (Part XI). `phase` = ATLAS phase that delivers the screen's content. */
enum class Screen(val route: String, @StringRes val title: Int, val icon: ImageVector, val phase: Int) {
    Dashboard("dashboard", R.string.nav_dashboard, Icons.Filled.Dashboard, 1),
    Markets("markets", R.string.nav_markets, Icons.Filled.Public, 1),
    NQ("instrument/NQ", R.string.nav_nq, Icons.Filled.ShowChart, 1),
    ES("instrument/ES", R.string.nav_es, Icons.Filled.ShowChart, 1),
    GC("instrument/GC", R.string.nav_gc, Icons.Filled.ShowChart, 1),
    Signals("signals", R.string.nav_signals, Icons.Filled.Bolt, 1),
    Charts("charts", R.string.nav_charts, Icons.Filled.CandlestickChart, 2),
    Strategies("strategies", R.string.nav_strategies, Icons.Filled.Hub, 3),
    Macro("macro", R.string.nav_macro, Icons.Filled.AccountBalance, 6),
    News("news", R.string.nav_news, Icons.Filled.Newspaper, 6),
    Performance("performance", R.string.nav_performance, Icons.Filled.Insights, 9),
    Execution("execution", R.string.nav_execution, Icons.Filled.Send, 10),
    History("history", R.string.nav_history, Icons.Filled.History, 10),
    Settings("settings", R.string.nav_settings, Icons.Filled.Settings, 1),
    Connection("connection", R.string.nav_connection, Icons.Filled.NetworkCheck, 1),
    ;

    val available get() = phase <= CURRENT_PHASE

    companion object {
        const val CURRENT_PHASE = 3
        fun fromRoute(route: String?): Screen = entries.firstOrNull { it.route == route } ?: Dashboard
    }
}

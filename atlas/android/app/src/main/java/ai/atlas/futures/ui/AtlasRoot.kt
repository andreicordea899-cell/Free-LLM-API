package ai.atlas.futures.ui

import ai.atlas.futures.MainViewModel
import ai.atlas.futures.R
import ai.atlas.futures.ui.screens.ChartScreen
import ai.atlas.futures.ui.screens.ConnectionScreen
import ai.atlas.futures.ui.screens.DashboardScreen
import ai.atlas.futures.ui.screens.InstrumentScreen
import ai.atlas.futures.ui.screens.LoginScreen
import ai.atlas.futures.ui.screens.MarketsScreen
import ai.atlas.futures.ui.screens.PlannedScreen
import ai.atlas.futures.ui.screens.StrategiesScreen
import ai.atlas.futures.ui.screens.SettingsScreen
import ai.atlas.futures.ui.screens.SignalsScreen
import ai.atlas.futures.ui.theme.AtlasColors
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Menu
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.DrawerValue
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.ModalDrawerSheet
import androidx.compose.material3.ModalNavigationDrawer
import androidx.compose.material3.NavigationDrawerItem
import androidx.compose.material3.NavigationDrawerItemDefaults
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.material3.rememberDrawerState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.currentBackStackEntryAsState
import androidx.navigation.compose.rememberNavController
import kotlinx.coroutines.launch

@Composable
fun AtlasRoot(vm: MainViewModel) {
    val state by vm.state.collectAsStateWithLifecycle()
    if (!state.loggedIn) {
        LoginScreen(state, onLogin = vm::login, onDismissError = vm::clearError)
    } else {
        AppShell(vm)
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun AppShell(vm: MainViewModel) {
    val state by vm.state.collectAsStateWithLifecycle()
    val nav = rememberNavController()
    val drawer = rememberDrawerState(DrawerValue.Closed)
    val scope = rememberCoroutineScope()
    val backStack by nav.currentBackStackEntryAsState()
    val current = Screen.fromRoute(backStack?.destination?.route?.let { route ->
        if (route.startsWith("instrument/")) "instrument/" + (backStack?.arguments?.getString("root") ?: "") else route
    })

    fun go(screen: Screen) {
        nav.navigate(screen.route) {
            popUpTo(Screen.Dashboard.route)
            launchSingleTop = true
        }
        scope.launch { drawer.close() }
    }

    ModalNavigationDrawer(
        drawerState = drawer,
        drawerContent = {
            ModalDrawerSheet(drawerContainerColor = AtlasColors.Surface) {
                Column0 {
                    Text(stringResource(R.string.app_name), Modifier.padding(20.dp), color = AtlasColors.Text)
                    Screen.entries.forEach { s ->
                        NavigationDrawerItem(
                            label = { Text(stringResource(s.title) + if (s.available) "" else "  ·  F${s.phase}") },
                            icon = { Icon(s.icon, contentDescription = null) },
                            selected = s == current,
                            onClick = { go(s) },
                            modifier = Modifier.padding(NavigationDrawerItemDefaults.ItemPadding),
                        )
                    }
                    Spacer(Modifier.height(16.dp))
                }
            }
        },
    ) {
        Scaffold(
            containerColor = AtlasColors.Background,
            topBar = {
                TopAppBar(
                    title = { Text(stringResource(current.title)) },
                    navigationIcon = {
                        IconButton(onClick = { scope.launch { drawer.open() } }) { Icon(Icons.Filled.Menu, null) }
                    },
                    actions = {
                        IconButton(onClick = vm::refresh) { Icon(Icons.Filled.Refresh, stringResource(R.string.refresh)) }
                    },
                    colors = TopAppBarDefaults.topAppBarColors(containerColor = AtlasColors.Background),
                )
            },
        ) { pad ->
            androidx.compose.foundation.layout.Column(Modifier.padding(pad)) {
                if (state.loading) LinearProgressIndicator(Modifier.padding(horizontal = 0.dp))
                NavHost(nav, startDestination = Screen.Dashboard.route) {
                    composable(Screen.Dashboard.route) { DashboardScreen(state, onOpen = ::go) }
                    composable(Screen.Markets.route) { MarketsScreen(state, onOpen = ::go) }
                    composable("instrument/{root}") { entry ->
                        val root = entry.arguments?.getString("root") ?: "NQ"
                        InstrumentScreen(root, state, onLoadContracts = vm::loadContracts)
                    }
                    composable(Screen.Signals.route) { SignalsScreen(state) }
                    composable(Screen.Charts.route) { ChartScreen(state, onSelect = vm::selectChart, onReload = vm::loadChart) }
                    composable(Screen.Strategies.route) {
                        StrategiesScreen(state, onSelect = vm::selectStrategies, onReload = vm::loadStrategies)
                    }
                    composable(Screen.Settings.route) { SettingsScreen(state, onLogout = vm::logout) }
                    composable(Screen.Connection.route) { ConnectionScreen(state) }
                    Screen.entries.filter { !it.available }.forEach { s ->
                        composable(s.route) { PlannedScreen(s) }
                    }
                }
            }
        }
    }
}

@Composable
private fun Column0(content: @Composable () -> Unit) {
    androidx.compose.foundation.layout.Column(Modifier.verticalScroll(rememberScrollState())) { content() }
}

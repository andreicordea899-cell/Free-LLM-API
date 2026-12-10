package ai.atlas.futures

import ai.atlas.futures.data.TokenStore
import android.app.Application

class AtlasApplication : Application() {
    lateinit var tokens: TokenStore
        private set

    override fun onCreate() {
        super.onCreate()
        tokens = TokenStore(this)
    }
}

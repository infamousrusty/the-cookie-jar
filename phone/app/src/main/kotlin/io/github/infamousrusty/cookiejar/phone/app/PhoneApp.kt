package io.github.infamousrusty.cookiejar.phone.app

import android.app.Application
import io.github.infamousrusty.cookiejar.phone.Repeats
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors

open class PhoneApp : Application() {
    /** All that touches the disk, one thing after the other, and never on the screen's thread. */
    val work: ExecutorService by lazy { Executors.newSingleThreadExecutor() }
    open val vault = Vault()
    val settings by lazy { Settings(this, vault) }
    val queue by lazy { Queue(this, vault) }
    val repeats = Repeats(System::currentTimeMillis)
}

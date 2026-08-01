package com.peuplc.companion

import android.app.Activity
import android.content.Intent
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.util.Log
import android.widget.Toast

/**
 * Launcher-only activity. The system fires this on every boot (because we are
 * the default HOME) and every time the user presses the Home button. We
 * immediately forward to Larix Broadcaster and finish ourselves.
 *
 * Larix is checked in two flavours so that a Pro upgrade later doesn't break
 * the boot flow.
 */
class MainActivity : Activity() {

    private val handler = Handler(Looper.getMainLooper())

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        launchLarixOrComplain()
        // Theme.NoDisplay makes onResume the right place to finish; doing it
        // in onCreate works on every recent Android version.
        finish()
    }

    /** Re-fired when the user comes back to Home; relaunch Larix. */
    override fun onNewIntent(intent: Intent?) {
        super.onNewIntent(intent)
        launchLarixOrComplain()
        finish()
    }

    private fun launchLarixOrComplain() {
        val pm = packageManager
        for (pkg in LARIX_CANDIDATES) {
            val launch = pm.getLaunchIntentForPackage(pkg) ?: continue
            launch.addFlags(
                Intent.FLAG_ACTIVITY_NEW_TASK or
                    Intent.FLAG_ACTIVITY_RESET_TASK_IF_NEEDED or
                    Intent.FLAG_ACTIVITY_CLEAR_TOP
            )
            try {
                startActivity(launch)
                Log.i(TAG, "launched $pkg")
                return
            } catch (e: Exception) {
                Log.w(TAG, "could not launch $pkg: ${e.message}")
            }
        }
        // No Larix flavour found — show a toast so the operator notices.
        handler.post {
            Toast.makeText(this, R_NOT_FOUND, Toast.LENGTH_LONG).show()
        }
        Log.e(TAG, "no Larix Broadcaster flavour installed")
    }

    companion object {
        private const val TAG = "peuplc.companion"
        private val LARIX_CANDIDATES = listOf(
            "com.wmspanel.larix_broadcaster_pro",
            "com.wmspanel.larix_broadcaster",
        )
        private const val R_NOT_FOUND =
            "Larix Broadcaster non installé — réinstaller et rebooter."
    }
}

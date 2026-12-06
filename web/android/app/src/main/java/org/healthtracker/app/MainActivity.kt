package org.healthtracker.app

import android.os.Bundle
import com.getcapacitor.BridgeActivity
import org.healthtracker.app.work.Schedule

class MainActivity : BridgeActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        registerPlugin(TrackerPlugin::class.java)
        super.onCreate(savedInstanceState)
        Notify.channels(this)
        Schedule.all(this) // idempotent: KEEP policies
    }
}

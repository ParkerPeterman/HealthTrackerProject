package org.healthtracker.app.queue

import android.content.Context
import androidx.room.Dao
import androidx.room.Database
import androidx.room.Entity
import androidx.room.Index
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.PrimaryKey
import androidx.room.Query
import androidx.room.Room
import androidx.room.RoomDatabase

/**
 * I4: the outbound event queue. `seq` (the row id) is the event's sequence number; the server
 * acknowledges the highest one it stored and everything at or below it is deleted. An event
 * re-queued with the same uuid (a span that grew, a notification that was removed) replaces
 * the older copy, and the server upserts it on (device, uuid).
 */
@Entity(tableName = "event", indices = [Index(value = ["uuid"], unique = true)])
data class QueuedEvent(
    @PrimaryKey(autoGenerate = true) val seq: Long = 0,
    val uuid: String,
    val type: String,
    val json: String,       // the event body without seq; only whitelisted fields are ever put here
    val createdAt: Long,
)

@Dao
interface EventDao {
    @Insert(onConflict = OnConflictStrategy.REPLACE)
    fun put(e: QueuedEvent): Long

    @Query("SELECT * FROM event ORDER BY seq LIMIT :n")
    fun oldest(n: Int): List<QueuedEvent>

    @Query("DELETE FROM event WHERE seq <= :seq")
    fun ackUpTo(seq: Long): Int

    @Query("SELECT count(*) FROM event")
    fun count(): Int

    @Query("SELECT min(createdAt) FROM event")
    fun oldestCreated(): Long?
}

@Database(entities = [QueuedEvent::class], version = 1, exportSchema = false)
abstract class QueueDb : RoomDatabase() {
    abstract fun events(): EventDao

    companion object {
        @Volatile private var db: QueueDb? = null
        fun get(ctx: Context): QueueDb = db ?: synchronized(this) {
            db ?: Room.databaseBuilder(ctx.applicationContext, QueueDb::class.java, "event_queue.db").build().also { db = it }
        }
    }
}

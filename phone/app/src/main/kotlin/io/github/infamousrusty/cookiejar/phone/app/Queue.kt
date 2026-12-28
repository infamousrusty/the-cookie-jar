package io.github.infamousrusty.cookiejar.phone.app

import android.content.ContentValues
import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import io.github.infamousrusty.cookiejar.phone.Waiting

/** The findings that wait, each encrypted. Only when one came is there to be read. */
class Queue(context: Context, private val vault: Vault) :
    SQLiteOpenHelper(context, "queue.db", null, 1), Waiting {

    init {
        setWriteAheadLoggingEnabled(false)
    }

    override fun onConfigure(db: SQLiteDatabase) {
        // What is deleted is written over, and not only marked as free.
        db.rawQuery("PRAGMA secure_delete = ON", null).use { it.moveToFirst() }
    }

    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL(
            "CREATE TABLE waiting (id INTEGER PRIMARY KEY AUTOINCREMENT, came INTEGER NOT NULL, " +
                "is_next INTEGER NOT NULL DEFAULT 0, finding BLOB NOT NULL)",
        )
        db.execSQL("CREATE TABLE lost (why TEXT PRIMARY KEY, count INTEGER NOT NULL)")
    }

    override fun onUpgrade(db: SQLiteDatabase, from: Int, to: Int) = error("no version before this one")

    /** Keeps a finding, unless so many came in the last minute that it is no detector's doing. */
    @Synchronized
    fun add(json: String): Boolean = write { db ->
        val now = System.currentTimeMillis()
        val lately = count(db, "came > ? AND came <= ?", now - 60_000, now)
        if (lately >= MOST_IN_A_MINUTE) {
            lose(db, "too_many_at_once", 1)
            return@write false
        }
        val row = ContentValues().apply {
            put("came", now)
            put("finding", vault.close(json, PURPOSE))
        }
        db.insertOrThrow("waiting", null, row)
        tidy(db, now)
        true
    }

    /** Deletes what is too old, and the oldest where there are too many. */
    private fun tidy(db: SQLiteDatabase, now: Long) {
        lose(db, "too_old", db.delete("waiting", "came < ?", arrayOf("${now - KEPT_MS}")))
        val over = count(db, "1") - MOST
        if (over > 0) {
            val oldest = "id IN (SELECT id FROM waiting ORDER BY id LIMIT ?)"
            lose(db, "too_many", db.delete("waiting", oldest, arrayOf("$over")))
        }
    }

    @Synchronized
    override fun next(most: Int): List<String> = write { db ->
        tidy(db, System.currentTimeMillis())
        readNext(db, most)
    }

    private fun readNext(db: SQLiteDatabase, most: Int): List<String> {
        while (true) {
            if (count(db, "is_next = 1") == 0L) {
                db.execSQL(
                    "UPDATE waiting SET is_next = 1 WHERE id IN (SELECT id FROM waiting ORDER BY id LIMIT ?)",
                    arrayOf<Any>(most),
                )
            }
            val found = mutableListOf<String>()
            val unread = mutableListOf<Long>()
            db.rawQuery("SELECT id, finding FROM waiting WHERE is_next = 1 ORDER BY id", null).use {
                while (it.moveToNext()) {
                    val finding = vault.open(it.getBlob(1), PURPOSE)
                    if (finding == null) unread += it.getLong(0) else found += finding
                }
            }
            // The key is gone, as after a reset of the keystore. Nobody can read them any more.
            unread.forEach { lose(db, "unreadable", db.delete("waiting", "id = ?", arrayOf("$it"))) }
            if (found.isNotEmpty() || unread.isEmpty()) return found
        }
    }

    @Synchronized
    override fun wasStored() {
        write { it.delete("waiting", "is_next = 1", null) }
    }

    @Synchronized
    override fun wasRefused() {
        write { lose(it, "refused", it.delete("waiting", "is_next = 1", null)) }
    }

    @Synchronized
    fun empty() {
        write {
            it.delete("waiting", null, null)
            it.delete("lost", null, null)
        }
    }

    fun size(): Long = count(readableDatabase, "1")

    /** How many findings were not sent and never will be, by reason. */
    fun lost(): Map<String, Long> = readableDatabase
        .rawQuery("SELECT why, count FROM lost ORDER BY why", null)
        .use { buildMap { while (it.moveToNext()) put(it.getString(0), it.getLong(1)) } }

    private fun lose(db: SQLiteDatabase, why: String, count: Int) {
        if (count == 0) return
        db.execSQL("INSERT OR IGNORE INTO lost VALUES (?, 0)", arrayOf<Any>(why))
        db.execSQL("UPDATE lost SET count = count + ? WHERE why = ?", arrayOf<Any>(count, why))
    }

    private fun count(db: SQLiteDatabase, where: String, vararg values: Long): Long =
        db.rawQuery("SELECT count(*) FROM waiting WHERE $where", values.map(Long::toString).toTypedArray())
            .use { if (it.moveToFirst()) it.getLong(0) else 0 }

    private fun <T> write(change: (SQLiteDatabase) -> T): T {
        val db = writableDatabase
        db.beginTransaction()
        try {
            return change(db).also { db.setTransactionSuccessful() }
        } finally {
            db.endTransaction()
        }
    }

    private companion object {
        const val PURPOSE = "finding"
        const val MOST = 5_000L
        const val MOST_IN_A_MINUTE = 120L
        const val KEPT_MS = 7 * 24 * 3_600_000L
    }
}

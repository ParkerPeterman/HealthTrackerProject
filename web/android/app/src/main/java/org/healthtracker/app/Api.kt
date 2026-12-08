package org.healthtracker.app

import android.content.Context
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.net.HttpURLConnection
import java.net.URL
import java.util.zip.GZIPOutputStream

class ApiException(val code: Int, message: String) : Exception(message)

/** Minimal HTTPS client for the workers (the WebView uses fetch). Tailnet only, no outside service. */
object Api {
    fun versionCode(): Int = BuildConfig.VERSION_CODE

    private fun open(ctx: Context, path: String, method: String): HttpURLConnection {
        val base = Secure.apiUrl(ctx) ?: throw ApiException(0, "not configured")
        val token = Secure.token(ctx) ?: throw ApiException(0, "no token")
        val c = URL(base + path).openConnection() as HttpURLConnection
        c.requestMethod = method
        c.connectTimeout = 15_000
        c.readTimeout = 60_000
        c.setRequestProperty("Authorization", "Bearer $token")
        c.setRequestProperty("X-App-Version", versionCode().toString())
        c.setRequestProperty("User-Agent", "healthtracker-android/${BuildConfig.VERSION_NAME}")
        return c
    }

    private fun read(c: HttpURLConnection): JSONObject {
        val code = c.responseCode
        val body = (if (code in 200..299) c.inputStream else c.errorStream)?.bufferedReader()?.use { it.readText() } ?: ""
        if (code !in 200..299) throw ApiException(code, body.take(300))
        return JSONObject(body)
    }

    fun get(ctx: Context, path: String): JSONObject {
        val c = open(ctx, path, "GET")
        try { return read(c) } finally { c.disconnect() }
    }

    fun postGzip(ctx: Context, path: String, json: String): JSONObject {
        val bytes = ByteArrayOutputStream().also { out -> GZIPOutputStream(out).use { it.write(json.toByteArray()) } }.toByteArray()
        val c = open(ctx, path, "POST")
        c.doOutput = true
        c.setRequestProperty("Content-Type", "application/json")
        c.setRequestProperty("Content-Encoding", "gzip")
        c.setFixedLengthStreamingMode(bytes.size)
        try {
            c.outputStream.use { it.write(bytes) }
            return read(c)
        } finally { c.disconnect() }
    }
}

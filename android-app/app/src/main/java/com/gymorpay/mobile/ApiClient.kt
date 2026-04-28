package com.gymorpay.mobile

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.asRequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.io.File
import java.util.concurrent.TimeUnit


data class ApiResponse(
    val code: Int,
    val body: String,
) {
    fun jsonOrNull(): JSONObject? = try {
        JSONObject(body)
    } catch (_: Exception) {
        null
    }
}


class ApiClient(private val baseUrl: String) {
    init {
        require(baseUrl.trim().startsWith("https://")) { "API base URL must use HTTPS" }
    }

    private val client = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(20, TimeUnit.SECONDS)
        .writeTimeout(20, TimeUnit.SECONDS)
        .callTimeout(30, TimeUnit.SECONDS)
        .build()
    private val jsonType = "application/json; charset=utf-8".toMediaType()

    private fun buildUrl(path: String): String {
        val root = baseUrl.trim().removeSuffix("/")
        val suffix = if (path.startsWith("/")) path else "/$path"
        return "$root$suffix"
    }

    suspend fun registerDevice(deviceId: String, keyId: String, publicKeyPem: String, pairingToken: String): ApiResponse {
        val body = JSONObject()
            .put("device_id", deviceId)
            .put("key_id", keyId)
            .put("public_key_pem", publicKeyPem)
            .put("pairing_token", pairingToken)
            .toString()
        val req = Request.Builder()
            .url(buildUrl("/api/v1/mobile/device/register"))
            .post(body.toRequestBody(jsonType))
            .header("Content-Type", "application/json")
            .build()
        return execute(req)
    }

    suspend fun requestChallenge(deviceId: String, keyId: String, appVersion: String): ApiResponse {
        val body = JSONObject()
            .put("device_id", deviceId)
            .put("key_id", keyId)
            .put("app_version", appVersion)
            .toString()
        val req = Request.Builder()
            .url(buildUrl("/api/v1/mobile/checkin/challenge"))
            .post(body.toRequestBody(jsonType))
            .header("Content-Type", "application/json")
            .build()
        return execute(req)
    }

    suspend fun submitCheckin(metadataJson: String, signature: String, imageFile: File): ApiResponse {
        val multipart = MultipartBody.Builder()
            .setType(MultipartBody.FORM)
            .addFormDataPart("metadata", metadataJson)
            .addFormDataPart("signature", signature)
            .addFormDataPart(
                "image",
                imageFile.name,
                imageFile.asRequestBody("image/jpeg".toMediaType())
            )
            .build()

        val req = Request.Builder()
            .url(buildUrl("/api/v1/mobile/checkin/submit"))
            .post(multipart)
            .build()
        return execute(req)
    }

    private suspend fun execute(request: Request): ApiResponse = withContext(Dispatchers.IO) {
        client.newCall(request).execute().use { resp ->
            ApiResponse(resp.code, resp.body.string())
        }
    }
}

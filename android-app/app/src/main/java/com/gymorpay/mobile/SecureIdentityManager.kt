package com.gymorpay.mobile

import android.content.Context
import android.util.Base64
import org.json.JSONObject
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.MessageDigest
import java.security.PrivateKey
import java.security.Signature
import java.security.spec.ECGenParameterSpec
import java.util.UUID
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties


class SecureIdentityManager(context: Context) {
    private val prefs = context.getSharedPreferences("gymorpay_mobile", Context.MODE_PRIVATE)

    fun getOrCreateDeviceId(): String {
        val existing = prefs.getString(KEY_DEVICE_ID, null)
        if (!existing.isNullOrBlank()) {
            return existing
        }
        val newId = UUID.randomUUID().toString()
        prefs.edit().putString(KEY_DEVICE_ID, newId).apply()
        return newId
    }

    fun keyId(): String = KEY_ALIAS

    fun ensureSigningKey(): Unit {
        val ks = KeyStore.getInstance(ANDROID_KEYSTORE).apply { load(null) }
        if (ks.containsAlias(KEY_ALIAS)) {
            return
        }

        val kpg = KeyPairGenerator.getInstance(KeyProperties.KEY_ALGORITHM_EC, ANDROID_KEYSTORE)
        val spec = KeyGenParameterSpec.Builder(
            KEY_ALIAS,
            KeyProperties.PURPOSE_SIGN or KeyProperties.PURPOSE_VERIFY,
        )
            .setAlgorithmParameterSpec(ECGenParameterSpec("secp256r1"))
            .setDigests(KeyProperties.DIGEST_SHA256)
            .setUserAuthenticationRequired(false)
            .build()

        kpg.initialize(spec)
        kpg.generateKeyPair()
    }

    fun publicKeyPem(): String {
        val ks = KeyStore.getInstance(ANDROID_KEYSTORE).apply { load(null) }
        val cert = ks.getCertificate(KEY_ALIAS) ?: error("missing signing key certificate")
        val publicBytes = cert.publicKey.encoded
        val base64 = Base64.encodeToString(publicBytes, Base64.NO_WRAP)
        val chunked = base64.chunked(64).joinToString("\n")
        return "-----BEGIN PUBLIC KEY-----\n$chunked\n-----END PUBLIC KEY-----"
    }

    fun signCanonical(canonical: String): String {
        val ks = KeyStore.getInstance(ANDROID_KEYSTORE).apply { load(null) }
        val privateKey = ks.getKey(KEY_ALIAS, null) as? PrivateKey ?: error("missing private key")

        val sig = Signature.getInstance("SHA256withECDSA")
        sig.initSign(privateKey)
        sig.update(canonical.toByteArray(Charsets.UTF_8))
        val signatureBytes = sig.sign()
        return Base64.encodeToString(signatureBytes, Base64.URL_SAFE or Base64.NO_WRAP or Base64.NO_PADDING)
    }

    fun sha256Hex(data: ByteArray): String {
        val digest = MessageDigest.getInstance("SHA-256").digest(data)
        return digest.joinToString("") { "%02x".format(it) }
    }

    companion object {
        private const val KEY_DEVICE_ID = "device_id"
        private const val KEY_ALIAS = "gymorpay_checkin_signing_v1"
        private const val ANDROID_KEYSTORE = "AndroidKeyStore"

        fun canonicalSigningString(metadata: JSONObject): String {
            val v = metadata.getInt("v")
            require(v == 1) { "metadata.v must be 1" }

            val lines = listOf(
                "v=1",
                "device_id=${metadata.getString("device_id")}",
                "key_id=${metadata.getString("key_id")}",
                "challenge_id=${metadata.getString("challenge_id")}",
                "nonce=${metadata.getString("nonce")}",
                "captured_at_unix_ms=${metadata.getLong("captured_at_unix_ms")}",
                "image_sha256=${metadata.getString("image_sha256").lowercase()}",
                "submission_id=${metadata.getString("submission_id")}",
            )
            return lines.joinToString("\n")
        }
    }
}

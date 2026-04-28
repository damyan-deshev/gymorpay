package com.gymorpay.mobile

import android.content.Intent
import android.os.Bundle
import android.widget.TextView
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.biometric.BiometricManager
import androidx.biometric.BiometricPrompt
import androidx.core.content.ContextCompat
import androidx.lifecycle.lifecycleScope
import com.google.android.material.button.MaterialButton
import kotlinx.coroutines.launch
import org.json.JSONObject
import java.io.File
import java.util.UUID


data class PendingChallenge(
    val challengeId: String,
    val nonce: String,
    val expiresAtUnixMs: Long,
)


class MainActivity : AppCompatActivity() {
    private lateinit var registerButton: MaterialButton
    private lateinit var challengeButton: MaterialButton
    private lateinit var checkinButton: MaterialButton
    private lateinit var baseUrlText: TextView
    private lateinit var logText: TextView

    private lateinit var apiClient: ApiClient
    private lateinit var identityManager: SecureIdentityManager

    private var pendingChallenge: PendingChallenge? = null

    private val captureLauncher = registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
        if (result.resultCode != RESULT_OK) {
            appendLog("capture canceled")
            return@registerForActivityResult
        }

        val path = result.data?.getStringExtra(CameraCaptureActivity.EXTRA_IMAGE_PATH)
        if (path.isNullOrBlank()) {
            appendLog("capture missing file path")
            return@registerForActivityResult
        }

        val file = File(path)
        lifecycleScope.launch {
            submitCapturedImage(file)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)

        registerButton = findViewById(R.id.registerButton)
        challengeButton = findViewById(R.id.challengeButton)
        checkinButton = findViewById(R.id.checkinButton)
        baseUrlText = findViewById(R.id.baseUrlText)
        logText = findViewById(R.id.logText)

        apiClient = ApiClient(BuildConfig.API_BASE_URL)
        identityManager = SecureIdentityManager(this)

        baseUrlText.text = "API: ${BuildConfig.API_BASE_URL}"

        registerButton.setOnClickListener {
            lifecycleScope.launch {
                registerDevice()
            }
        }

        challengeButton.setOnClickListener {
            lifecycleScope.launch {
                requestChallenge()
            }
        }

        checkinButton.setOnClickListener {
            biometricThenCapture()
        }

        appendLog("ready")
    }

    private suspend fun registerDevice() {
        try {
            identityManager.ensureSigningKey()
            val deviceId = identityManager.getOrCreateDeviceId()
            val keyId = identityManager.keyId()
            val pub = identityManager.publicKeyPem()

            val resp = apiClient.registerDevice(
                deviceId = deviceId,
                keyId = keyId,
                publicKeyPem = pub,
                pairingToken = BuildConfig.PAIRING_TOKEN,
            )
            appendLog("register ${resp.code}: ${resp.body}")
        } catch (exc: Exception) {
            appendLog("register error: ${exc::class.java.simpleName}")
        }
    }

    private suspend fun requestChallenge() {
        try {
            val deviceId = identityManager.getOrCreateDeviceId()
            val keyId = identityManager.keyId()

            val resp = apiClient.requestChallenge(deviceId, keyId, BuildConfig.VERSION_NAME)
            if (resp.code != 200) {
                appendLog("challenge ${resp.code}: ${resp.body}")
                return
            }

            val body = resp.jsonOrNull() ?: run {
                appendLog("challenge parse failed")
                return
            }

            pendingChallenge = PendingChallenge(
                challengeId = body.getString("challenge_id"),
                nonce = body.getString("nonce"),
                expiresAtUnixMs = body.getLong("expires_at_unix_ms"),
            )
            appendLog("challenge ready: ${pendingChallenge?.challengeId}")
        } catch (exc: Exception) {
            appendLog("challenge error: ${exc::class.java.simpleName}")
        }
    }

    private fun biometricThenCapture() {
        val challenge = pendingChallenge
        if (challenge == null) {
            appendLog("request challenge first")
            return
        }
        if (System.currentTimeMillis() > challenge.expiresAtUnixMs) {
            appendLog("challenge expired, request a new one")
            return
        }

        val biometricManager = BiometricManager.from(this)
        val canAuth = biometricManager.canAuthenticate(BiometricManager.Authenticators.BIOMETRIC_STRONG)
        if (canAuth != BiometricManager.BIOMETRIC_SUCCESS) {
            appendLog("biometric unavailable: $canAuth")
            return
        }

        val prompt = BiometricPrompt(
            this,
            ContextCompat.getMainExecutor(this),
            object : BiometricPrompt.AuthenticationCallback() {
                override fun onAuthenticationSucceeded(result: BiometricPrompt.AuthenticationResult) {
                    appendLog("biometric ok, opening live camera")
                    val intent = Intent(this@MainActivity, CameraCaptureActivity::class.java)
                    captureLauncher.launch(intent)
                }

                override fun onAuthenticationError(errorCode: Int, errString: CharSequence) {
                    appendLog("biometric error: $errString")
                }

                override fun onAuthenticationFailed() {
                    appendLog("biometric failed")
                }
            }
        )

        val promptInfo = BiometricPrompt.PromptInfo.Builder()
            .setTitle("GymOrPay authentication")
            .setSubtitle("Authenticate to unlock camera capture")
            .setNegativeButtonText("Cancel")
            .setAllowedAuthenticators(BiometricManager.Authenticators.BIOMETRIC_STRONG)
            .build()

        prompt.authenticate(promptInfo)
    }

    private suspend fun submitCapturedImage(file: File) {
        val challenge = pendingChallenge
        if (challenge == null) {
            appendLog("no active challenge")
            return
        }

        try {
            val imageBytes = file.readBytes()
            val imageSha = identityManager.sha256Hex(imageBytes)
            val submissionId = "sub_${UUID.randomUUID().toString().replace("-", "")}"
            val nowMs = System.currentTimeMillis()

            val metadata = JSONObject()
                .put("v", 1)
                .put("device_id", identityManager.getOrCreateDeviceId())
                .put("key_id", identityManager.keyId())
                .put("challenge_id", challenge.challengeId)
                .put("nonce", challenge.nonce)
                .put("captured_at_unix_ms", nowMs)
                .put("image_sha256", imageSha)
                .put("submission_id", submissionId)

            val canonical = SecureIdentityManager.canonicalSigningString(metadata)
            val signature = identityManager.signCanonical(canonical)

            val resp = apiClient.submitCheckin(metadata.toString(), signature, file)
            appendLog("submit ${resp.code}: ${resp.body}")

            // Every challenge is single use, successful or rejected by model.
            pendingChallenge = null
        } catch (exc: Exception) {
            appendLog("submit error: ${exc::class.java.simpleName}")
        } finally {
            file.delete()
        }
    }

    private fun appendLog(line: String) {
        val current = logText.text?.toString().orEmpty()
        val next = if (current.isBlank()) line else "$current\n$line"
        logText.text = next
    }
}

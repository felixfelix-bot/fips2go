package org.fips.android

import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.graphics.drawable.GradientDrawable
import android.os.Bundle
import android.view.View
import android.widget.ImageButton
import android.widget.LinearLayout
import android.widget.TextView
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import com.google.android.material.appbar.MaterialToolbar
import com.google.android.material.button.MaterialButton
import com.google.android.material.card.MaterialCardView
import com.google.android.material.color.MaterialColors
import org.json.JSONObject
import java.text.DateFormat
import java.util.Date
import java.util.Locale
import kotlin.concurrent.thread
import org.fips.android.ConfigStore as CS

/**
 * Buying from a paid exit through the TollGate safety gate: the exit's terms,
 * the day's cap and what is left of it, what is in quarantine, the package the
 * exit granted, and the claims the gate holds.
 *
 * This screen adds no wallet of its own: the purchase goes through the same
 * shim seam as [ShopActivity] ([FipsNative.shop], `shim/src/shop.rs`), where
 * the gate reserves sat and refuses what it will not allow. Every decision the
 * buyer is shown is made by [BuyerModel] on the shim's own JSON, so the screen
 * only displays what the gate will do rather than promising something else.
 *
 * Choosing an exit is a separate, explicit action ([R.id.buyer_use_exit]):
 * buying at an exit selects nothing, and the route stays as the buyer left it.
 */
class BuyerActivity : AppCompatActivity() {

    private lateinit var npub: String
    private var port = ShopActivity.DEFAULT_PORT

    private var terms: BuyerModel.Terms? = null
    private var budget: BuyerModel.Budget? = null
    private var chosen: String? = null
    private var grant: BuyerModel.Grant? = null
    private var claims: List<BuyerModel.Claim> = emptyList()
    @Volatile private var busy = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // A package's key and the buyer's money are not for screenshots.
        Ui.secure(window)
        setContentView(R.layout.activity_buyer)
        npub = intent.getStringExtra(ShopActivity.EXTRA_NPUB).orEmpty()
        port = intent.getIntExtra(ShopActivity.EXTRA_PORT, ShopActivity.DEFAULT_PORT)
        chosen = savedInstanceState?.getString(STATE_CHOSEN)
        findViewById<MaterialToolbar>(R.id.toolbar).apply {
            setNavigationOnClickListener { finish() }
            InfoTips.onToolbar(findViewById<MaterialToolbar>(R.id.toolbar), getString(R.string.exits_summary))
        }
        findViewById<MaterialButton>(R.id.buyer_buy).setOnClickListener { buy() }
        findViewById<MaterialButton>(R.id.buyer_use_exit).setOnClickListener { useExit() }
        if (npub.isEmpty()) {
            status(getString(R.string.buyer_no_exit))
            return
        }
        load()
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        outState.putString(STATE_CHOSEN, chosen)
    }

    /** Ask the shim, off the main thread; [then] on it with the answer. */
    private fun call(action: String, params: JSONObject = JSONObject(), then: (JSONObject) -> Unit) {
        thread(name = "fips-buyer") {
            val answer = ask(action, params)
            runOnUiThread { if (!isFinishing && !isDestroyed) then(answer) }
        }
    }

    private fun ask(action: String, params: JSONObject = JSONObject()): JSONObject = try {
        JSONObject(FipsNative.shop(action, npub, port, params.toString(), shopDir().path, TIMEOUT_MS))
    } catch (e: Throwable) {
        JSONObject().put("error", e.toString())
    }

    private fun shopDir() = ShopActivity.shopDir(this)

    private fun status(text: String?) {
        findViewById<TextView>(R.id.buyer_status).apply {
            this.text = text.orEmpty()
            visibility = if (text.isNullOrEmpty()) View.GONE else View.VISIBLE
        }
    }

    // ---- the journey --------------------------------------------------------

    /** Terms first: the exit's own answer, then the gate's day cap. */
    private fun load() {
        if (!FipsNative.isRunning()) {
            status(getString(R.string.buyer_connect_first))
            return
        }
        status(getString(R.string.buyer_asking_exit))
        call("terms") { answer ->
            if (answer.has("error")) {
                status(getString(R.string.buyer_exit_not_asked, answer.optString("error")))
                return@call
            }
            val t = BuyerModel.terms(answer.toString())
            if (t == null) {
                status(getString(R.string.buyer_exit_no_terms))
                return@call
            }
            terms = t
            status(null)
            showTerms(t)
            loadPolicy()
        }
    }

    private fun loadPolicy() {
        call("policy") { answer ->
            if (answer.has("error")) {
                status(getString(R.string.buyer_policy_failed, answer.optString("error")))
                return@call
            }
            val b = BuyerModel.budget(answer.toString())
            if (b == null) {
                status(getString(R.string.buyer_policy_failed, answer.toString()))
                return@call
            }
            budget = b
            claims = BuyerModel.claims(answer.toString())
            showBudget(b)
            showPackages(b)
            showClaims()
            loadGrant()
        }
    }

    /** The package the exit keeps for this phone, if it keeps one. */
    private fun loadGrant() {
        call("package") { answer ->
            val g = BuyerModel.grant(answer.toString())
            grant = g
            showGrant(g)
        }
    }

    private fun showTerms(t: BuyerModel.Terms) {
        val country = t.exit.country
        val shown = t.exit.name.ifEmpty { t.exit.npub.take(16) + "…" }
        findViewById<TextView>(R.id.buyer_exit_name).text = country?.let { "${flag(it)}  $shown" } ?: shown
        findViewById<TextView>(R.id.buyer_exit_where).apply {
            text = country?.let { getString(R.string.shop_where_price, it, getString(R.string.shop_price_short, whole(t.priceMsatPerGb / 1000))) }
                ?: getString(R.string.shop_price_short, whole(t.priceMsatPerGb / 1000))
            visibility = View.VISIBLE
        }
        findViewById<TextView>(R.id.buyer_exit_about).apply {
            text = t.exit.about
            visibility = if (t.exit.about.isEmpty()) View.GONE else View.VISIBLE
        }
        findViewById<View>(R.id.buyer_exit_paused).apply {
            visibility = if (t.paused) View.VISIBLE else View.GONE
            (this as TextView).text = getString(R.string.shop_paused)
        }
        if (t.packages.isEmpty()) {
            status(getString(R.string.buyer_exit_no_terms))
        }
        if (t.packages.isNotEmpty() && chosen == null) chosen = t.packages.first().id
    }

    private fun showBudget(b: BuyerModel.Budget) {
        findViewById<TextView>(R.id.buyer_budget_left).text =
            getString(R.string.buyer_budget_left, whole(b.availableSat))
        val detail = getString(R.string.buyer_budget_detail, whole(b.limitSat), whole(b.reservedSat), whole(b.spentSat))
        val quarantined = if (b.quarantined > 0) {
            "\n" + resources.getQuantityString(R.plurals.buyer_budget_quarantined, b.quarantined, b.quarantined)
        } else {
            ""
        }
        findViewById<TextView>(R.id.buyer_budget_detail).text = detail + quarantined
        findViewById<TextView>(R.id.buyer_budget_channels).text = getString(R.string.buyer_budget_channels_off)
    }

    /** One card per package, each showing what would be left of the day's cap. */
    private fun showPackages(b: BuyerModel.Budget) {
        val t = terms ?: return
        val list = findViewById<LinearLayout>(R.id.buyer_packages)
        list.removeAllViews()
        for (pkg in t.packages) {
            val d = BuyerModel.decide(t, pkg.id, b)
            val selected = pkg.id == chosen
            val card = MaterialCardView(this).apply {
                layoutParams = LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT,
                ).apply { bottomMargin = dp(10) }
                radius = dp(20).toFloat()
                cardElevation = 0f
                setCardBackgroundColor(
                    MaterialColors.getColor(window.decorView, com.google.android.material.R.attr.colorSurfaceContainer)
                )
                strokeWidth = if (selected) dp(2) else 0
                strokeColor = MaterialColors.getColor(window.decorView, com.google.android.material.R.attr.colorPrimary)
                isClickable = true
                isFocusable = true
                setOnClickListener {
                    chosen = pkg.id
                    showPackages(b)
                    showDecision(b)
                }
            }
            val row = LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = android.view.Gravity.CENTER_VERTICAL
                setPaddingRelative(dp(20), dp(18), dp(16), dp(18))
            }
            val left = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
            }
            left.addView(TextView(this).apply {
                setTextAppearance(com.google.android.material.R.style.TextAppearance_Material3_HeadlineSmall)
                textAlignment = View.TEXT_ALIGNMENT_VIEW_START
                text = bytes(pkg.bytes)
            })
            left.addView(TextView(this).apply {
                setTextAppearance(com.google.android.material.R.style.TextAppearance_Material3_BodyMedium)
                setTextColor(MaterialColors.getColor(window.decorView, com.google.android.material.R.attr.colorOnSurfaceVariant))
                textAlignment = View.TEXT_ALIGNMENT_VIEW_START
                text = Ui.term(this@BuyerActivity, pkgJson(pkg))
            })
            left.addView(TextView(this).apply {
                setTextAppearance(com.google.android.material.R.style.TextAppearance_Material3_BodySmall)
                setTextColor(
                    MaterialColors.getColor(
                        window.decorView,
                        if (d.verdict == BuyerModel.Verdict.OK) com.google.android.material.R.attr.colorOnSurfaceVariant
                        else com.google.android.material.R.attr.colorError,
                    ),
                )
                textAlignment = View.TEXT_ALIGNMENT_VIEW_START
                text = when (d.verdict) {
                    BuyerModel.Verdict.OK -> getString(R.string.buyer_left_after, whole(d.remainingAfterSat))
                    BuyerModel.Verdict.OVER_CAP -> getString(R.string.buyer_over_cap, whole(b.availableSat))
                    BuyerModel.Verdict.PAUSED -> getString(R.string.buyer_decision_paused)
                    BuyerModel.Verdict.NO_SUCH_PACKAGE -> getString(R.string.buyer_decision_no_such, pkg.id)
                }
            })
            row.addView(left)
            row.addView(TextView(this).apply {
                setTextAppearance(com.google.android.material.R.style.TextAppearance_Material3_TitleMedium)
                setTextColor(MaterialColors.getColor(window.decorView, com.google.android.material.R.attr.colorOnPrimaryContainer))
                background = GradientDrawable().apply {
                    cornerRadius = dp(20).toFloat()
                    setColor(MaterialColors.getColor(window.decorView, com.google.android.material.R.attr.colorPrimaryContainer, Color.DKGRAY))
                }
                setPadding(dp(16), dp(8), dp(16), dp(8))
                text = getString(R.string.shop_price_pill, whole(pkg.sat))
            })
            card.addView(row)
            list.addView(card)
        }
        showDecision(b)
    }

    /** The verdict on the chosen package, and the button that sends it. */
    private fun showDecision(b: BuyerModel.Budget) {
        val t = terms ?: return
        val id = chosen ?: return
        val d = BuyerModel.decide(t, id, b)
        findViewById<TextView>(R.id.buyer_decision).apply {
            text = when (d.verdict) {
                BuyerModel.Verdict.OK ->
                    getString(R.string.buyer_decision_ok, bytes(d.pkg!!.bytes), Ui.term(this@BuyerActivity, pkgJson(d.pkg)), whole(d.pkg.sat))
                BuyerModel.Verdict.OVER_CAP ->
                    getString(R.string.buyer_decision_over_cap, d.pkg!!.sat, b.availableSat)
                BuyerModel.Verdict.PAUSED -> getString(R.string.buyer_decision_paused)
                BuyerModel.Verdict.NO_SUCH_PACKAGE -> getString(R.string.buyer_decision_no_such, id)
            }
            setTextColor(
                MaterialColors.getColor(
                    window.decorView,
                    if (d.verdict == BuyerModel.Verdict.OK) com.google.android.material.R.attr.colorOnSurface
                    else com.google.android.material.R.attr.colorError,
                ),
            )
            visibility = View.VISIBLE
        }
        val ok = d.verdict == BuyerModel.Verdict.OK
        findViewById<MaterialButton>(R.id.buyer_buy).apply {
            visibility = if (ok) View.VISIBLE else View.GONE
            isEnabled = ok && !busy
        }
        findViewById<TextView>(R.id.buyer_buy_note).apply {
            text = getString(R.string.buyer_buy_note)
            visibility = if (ok) View.VISIBLE else View.GONE
        }
    }

    private fun showGrant(g: BuyerModel.Grant?) {
        val header = findViewById<View>(R.id.buyer_grant_header)
        val line = findViewById<TextView>(R.id.buyer_grant)
        val use = findViewById<MaterialButton>(R.id.buyer_use_exit)
        if (g == null) {
            header.visibility = View.GONE
            line.visibility = View.GONE
            use.visibility = View.GONE
            return
        }
        header.visibility = View.VISIBLE
        line.visibility = View.VISIBLE
        line.text = if (g.until != null) {
            getString(R.string.buyer_grant_line, g.id, g.standing, bytes(g.bytesLeft), date(g.until))
        } else {
            getString(R.string.buyer_grant_line_open, g.id, g.standing, bytes(g.bytesLeft))
        }
        line.text = listOf(
            line.text.toString(),
            getString(if (g.you) R.string.buyer_grant_you else R.string.buyer_grant_not_you),
        ).joinToString(" ")
        // The button is offered where there is a package to be in: it joins
        // this phone first where it is not a member, then selects the exit.
        use.visibility = if (BuyerModel.useAction(g) == null) View.GONE else View.VISIBLE
    }

    private fun showClaims() {
        val header = findViewById<View>(R.id.buyer_claims_header)
        val list = findViewById<LinearLayout>(R.id.buyer_claims)
        list.removeAllViews()
        if (claims.isEmpty()) {
            header.visibility = View.GONE
            return
        }
        header.visibility = View.VISIBLE
        for (claim in claims) {
            val quarantined = claim.state == "Unknown"
            val line = TextView(this).apply {
                setPaddingRelative(dp(4), dp(6), dp(4), dp(2))
                textAlignment = View.TEXT_ALIGNMENT_VIEW_START
                text = if (quarantined) {
                    getString(R.string.buyer_claim_quarantined, claim.pkg, claim.sat, Ui.since(claim.at))
                } else {
                    getString(R.string.buyer_claim_line, claim.pkg, claim.state, claim.sat)
                }
                setTextColor(
                    MaterialColors.getColor(
                        window.decorView,
                        if (quarantined) com.google.android.material.R.attr.colorError
                        else com.google.android.material.R.attr.colorOnSurface,
                    ),
                )
            }
            list.addView(line)
            if (!quarantined) continue
            val row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
            row.addView(MaterialButton(this, null, com.google.android.material.R.attr.borderlessButtonStyle).apply {
                text = getString(R.string.buyer_reconcile_spent)
                setOnClickListener { reconcile(claim, true) }
            })
            row.addView(MaterialButton(this, null, com.google.android.material.R.attr.borderlessButtonStyle).apply {
                text = getString(R.string.buyer_reconcile_not_spent)
                setOnClickListener { reconcile(claim, false) }
            })
            list.addView(row)
        }
    }

    // ---- actions the buyer takes ------------------------------------------

    /**
     * Buy the chosen package as the screen showed it. The same shim gate
     * reserves the day's cap and refuses what it will not allow; this app
     * holds no money of its own and spends nothing by itself.
     */
    private fun buy() {
        if (busy) return
        val pkg = terms?.packages?.firstOrNull { it.id == chosen } ?: return
        val field = android.widget.EditText(this).apply {
            hint = "cashuB…"
            Ui.secretInput(this)
            maxLines = 4
        }
        val box = LinearLayout(this).apply {
            setPadding(dp(20), dp(8), dp(20), 0)
            addView(field, LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT))
        }
        AlertDialog.Builder(this)
            .setTitle(R.string.shop_token_title)
            .setMessage(R.string.shop_token_message)
            .setView(box)
            .setPositiveButton(R.string.buyer_buy) { _, _ ->
                val token = field.text.toString().trim()
                if (token.isEmpty()) return@setPositiveButton
                sendBuy(pkg, token)
            }
            .setNegativeButton(R.string.shop_cancel, null)
            .create()
            .apply { Ui.secure(window) }
            .show()
    }

    private fun sendBuy(pkg: BuyerModel.Package, token: String) {
        busy = true
        status(getString(R.string.buyer_buying))
        val params = JSONObject()
            .put("package", pkg.id)
            .put("method", "cashu")
            .put("token", token)
            .put("sat", pkg.sat)
            .put("bytes", pkg.bytes)
        if (pkg.seconds != null) params.put("seconds", pkg.seconds) else params.put("days", pkg.days ?: 0)
        call("buy", params) { answer ->
            busy = false
            val text = when {
                !answer.has("error") -> getString(R.string.buyer_bought, answer.optLong("paid_sat"))
                answer.optBoolean("waiting") -> getString(
                    R.string.buyer_buy_unknown, answer.optString("error"), getString(R.string.buyer_buy_unknown_quarantine),
                )
                else -> getString(R.string.buyer_buy_refused, answer.optString("error"))
            }
            status(text)
            showDecision(budget ?: return@call)
            loadPolicy()
            loadGrant()
        }
    }

    /** The buyer's word on a purchase whose outcome is not known. */
    private fun reconcile(claim: BuyerModel.Claim, succeeded: Boolean) {
        if (busy) return
        busy = true
        call("reconcile", JSONObject().put("claim", claim.id).put("succeeded", succeeded)) { answer ->
            busy = false
            if (answer.has("error")) {
                status(getString(R.string.buyer_reconcile_failed, answer.optString("error")))
                return@call
            }
            status(
                getString(
                    if (succeeded) R.string.buyer_reconciled_spent else R.string.buyer_reconciled_not_spent,
                    claim.pkg,
                ),
            )
            val b = BuyerModel.budget(answer.toString())
            if (b != null) {
                budget = b
                claims = BuyerModel.claims(answer.toString())
                showBudget(b)
                showPackages(b)
                showClaims()
            }
        }
    }

    /**
     * The buyer's explicit choice: put this phone into the package the exit
     * granted (where it is not in it yet), then make this exit the phone's
     * route. Nothing selects an exit by itself; only this does.
     */
    private fun useExit() {
        if (npub.isEmpty()) return
        when (BuyerModel.useAction(grant)) {
            null -> return
            BuyerModel.UseAction.JOIN -> call("join") { answer ->
                if (answer.has("error")) {
                    status(getString(R.string.buyer_join_failed, answer.optString("error")))
                    return@call
                }
                loadGrant()
                selectExit()
            }
            BuyerModel.UseAction.SELECT -> selectExit()
        }
    }

    private fun selectExit() {
        val name = terms?.exit?.name?.takeIf { it.isNotBlank() } ?: npub.take(16) + "…"
        val nodes = CS.exitNodes(this).toMutableList()
        if (nodes.none { it.npub == npub }) {
            if (nodes.size >= CS.MAX_EXITS) {
                Ui.snack(findViewById(R.id.buyer_claims), resources.getQuantityString(R.plurals.exits_error_full, CS.MAX_EXITS, CS.MAX_EXITS))
                return
            }
            nodes.add(CS.ExitNode(name, npub))
            CS.setExitNodes(this, nodes)
        }
        CS.selectExit(this, npub)
        FipsVpnService.requestRebind(this)
        status(getString(R.string.exits_apply_hint))
    }

    // ---- small helpers -----------------------------------------------------

    private fun pkgJson(p: BuyerModel.Package): JSONObject = JSONObject().apply {
        if (p.seconds != null) put("seconds", p.seconds) else put("days", p.days ?: 0)
    }

    private fun date(unix: Long): String =
        DateFormat.getDateTimeInstance(DateFormat.MEDIUM, DateFormat.SHORT).format(Date(unix * 1000))

    private fun flag(code: String): String =
        code.uppercase(Locale.ROOT).map { String(Character.toChars(0x1F1E6 + (it - 'A'))) }.joinToString("")

    private fun dp(n: Int) = (n * resources.displayMetrics.density).toInt()

    private fun whole(n: Long): String = Ui.decimal(this, java.math.BigDecimal.valueOf(n))

    private fun bytes(n: Long) = Ui.bytes(this, n)

    companion object {
        private const val STATE_CHOSEN = "chosen"
        private const val TIMEOUT_MS = 40_000

        fun intent(context: Context, npub: String, port: Int, name: String) =
            Intent(context, BuyerActivity::class.java)
                .putExtra(ShopActivity.EXTRA_NPUB, npub)
                .putExtra(ShopActivity.EXTRA_PORT, port)
                .putExtra(ShopActivity.EXTRA_NAME, name)
    }
}

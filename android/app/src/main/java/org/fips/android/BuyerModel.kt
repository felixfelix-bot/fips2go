package org.fips.android

import org.json.JSONObject

/**
 * The buyer journey's decisions, as pure Kotlin: what the exit's terms say,
 * what the TollGate safety gate allows, and what is in quarantine. No
 * Android types, so the decisions are verified on the host
 * (`BuyerModelTest`) without an emulator; `BuyerActivity` only shows them.
 *
 * The shapes are the shim's own (`shim/src/shop.rs`): `terms` and `policy`
 * as the JNI shop seam returns them, and `reconcile` to settle a purchase
 * whose outcome was not known.
 */
object BuyerModel {

    /** What the exit sells, as its `terms` action says it. */
    data class Terms(
        val exit: Exit,
        val packages: List<Package>,
        val methods: List<String>,
        val mints: List<String>,
        val paused: Boolean,
        val priceMsatPerGb: Long,
    )

    data class Exit(val npub: String, val name: String, val about: String, val country: String?)

    /** One package, as the exit shows it: a term is days or (for an exit on a phone) seconds. */
    data class Package(
        val id: String,
        val bytes: Long,
        val sat: Long,
        val days: Int?,
        val seconds: Long?,
    )

    /** What the TollGate safety gate decided for this exit: the day's cap and what is left of it. */
    data class Budget(
        val limitSat: Long,
        val reservedSat: Long,
        val spentSat: Long,
        val availableSat: Long,
        val quarantined: Int,
        val channels: Boolean,
    )

    /** One claim the gate holds, by the id `reconcile` takes. */
    data class Claim(
        val id: String,
        val state: String,
        val pkg: String,
        val sat: Long,
        val mint: String,
        val at: Long,
    )

    /** The verdict on a package the buyer is about to buy. */
    enum class Verdict { OK, PAUSED, OVER_CAP, NO_SUCH_PACKAGE }

    /**
     * What the exit says this phone has there: the package it granted, and
     * what is left of it. The shim's `package` action, which is the exit's
     * own account of the grant (fips-exit's `docs/accounts.md`): the buyer
     * sees what was given, and only after a purchase does one exist to show.
     */
    data class Grant(
        val id: String,
        val standing: String,
        val bytesLeft: Long,
        val until: Long?,
        val members: Int,
        val you: Boolean,
    )

    /**
     * [verdict] is what may happen; [remainingAfterSat] is what would be left
     * of the day's cap if the purchase went through (unchanged where it
     * cannot), so the screen can show the decision before the buyer commits.
     */
    data class Decision(
        val verdict: Verdict,
        val pkg: Package?,
        val remainingAfterSat: Long,
        val reason: String,
    )

    // ---- reading what the exit says -----------------------------------------

    /** The exit's terms, or null where the shim's answer is not terms at all. */
    fun terms(json: String): Terms? {
        val root = try {
            JSONObject(json)
        } catch (e: Exception) {
            null
        } ?: return null
        val exit = root.optJSONObject("exit") ?: return null
        val npub = exit.optString("npub")
        if (npub.isEmpty()) return null
        val packages = ArrayList<Package>()
        root.optJSONArray("packages")?.let { arr ->
            for (i in 0 until arr.length()) {
                val o = arr.optJSONObject(i) ?: continue
                val id = o.optString("id")
                if (id.isEmpty()) continue
                val seconds = if (o.has("seconds") && !o.isNull("seconds")) o.optLong("seconds") else null
                val days = if (seconds == null) o.optInt("days") else null
                packages.add(
                    Package(
                        id = id,
                        bytes = o.optLong("bytes"),
                        sat = o.optLong("sat"),
                        days = days,
                        seconds = seconds,
                    )
                )
            }
        }
        val methods = strings(root.optJSONArray("methods"))
        val mints = strings(root.optJSONArray("mints"))
        val country = exit.optString("country").takeIf { it.length == 2 && !exit.isNull("country") }
        return Terms(
            exit = Exit(npub, exit.optString("name"), exit.optString("about"), country),
            packages = packages,
            methods = methods,
            mints = mints,
            paused = root.optBoolean("paused", false),
            priceMsatPerGb = root.optLong("price_msat_per_gb"),
        )
    }

    private fun strings(arr: org.json.JSONArray?): List<String> {
        val out = ArrayList<String>()
        if (arr != null) for (i in 0 until arr.length()) {
            val s = arr.optString(i)
            if (s.isNotEmpty()) out.add(s)
        }
        return out
    }

    // ---- reading what the gate decided --------------------------------------

    /** The policy summary, or null where the shim's answer is not one. */
    fun budget(json: String): Budget? {
        val root = try {
            JSONObject(json)
        } catch (e: Exception) {
            null
        } ?: return null
        if (!root.has("limit_sat")) return null
        return Budget(
            limitSat = root.optLong("limit_sat"),
            reservedSat = root.optLong("reserved_sat"),
            spentSat = root.optLong("spent_sat"),
            availableSat = root.optLong("available_sat"),
            quarantined = root.optInt("quarantined"),
            channels = root.optBoolean("channels", false),
        )
    }

    /** Every claim the gate holds, oldest first as the shim writes them. */
    fun claims(json: String): List<Claim> {
        val root = try {
            JSONObject(json)
        } catch (e: Exception) {
            null
        } ?: return emptyList()
        val arr = root.optJSONArray("claims") ?: return emptyList()
        val out = ArrayList<Claim>()
        for (i in 0 until arr.length()) {
            val o = arr.optJSONObject(i) ?: continue
            out.add(
                Claim(
                    id = o.optString("id"),
                    state = o.optString("state"),
                    pkg = o.optString("package"),
                    sat = o.optLong("sat"),
                    mint = o.optString("mint"),
                    at = o.optLong("at"),
                )
            )
        }
        return out
    }

    /** The claims in quarantine: a purchase whose outcome is not known, and
     *  which only the buyer's word (`reconcile`) settles. Nothing retries
     *  them by itself. */
    fun quarantined(json: String): List<Claim> = claims(json).filter { it.state == "Unknown" }

    /** How many claims stand in each state, for a header: `Succeeded` 2,
     *  `Unknown` 1. Nothing held counts nothing. */
    fun states(claims: List<Claim>): Map<String, Int> =
        claims.groupingBy { it.state }.eachCount()

    /** What the exit says this phone has there (the `package` action), or
     *  null where it holds no package for this exit: an answer with no id,
     *  or not the answer at all. */
    fun grant(json: String): Grant? {
        val root = try {
            JSONObject(json)
        } catch (e: Exception) {
            null
        } ?: return null
        val id = root.optString("id")
        if (id.isEmpty()) return null
        return Grant(
            id = id,
            standing = root.optString("standing"),
            bytesLeft = root.optLong("bytes_left"),
            until = if (root.has("until") && !root.isNull("until")) root.optLong("until") else null,
            members = root.optJSONArray("members")?.length() ?: 0,
            you = root.optBoolean("you", false),
        )
    }

    /**
     * Selecting an exit for this phone's route is offered only where the exit
     * has granted a package and this phone is in it ([useAction]): selecting
     * one this phone is not a member of would leave its traffic nowhere.
     */
    /** What the "use it on this phone" button does, from what the exit says
     *  this phone holds there. */
    enum class UseAction { JOIN, SELECT }

    /**
     * The button's meaning: `JOIN` where the exit keeps a package for this
     * phone and it is not in it (the button puts it in first, then selects),
     * `SELECT` where it is already in it, and null — no button — where there
     * is no package to be in. Nothing is selected by itself: selecting is what
     * the button does, and only after the buyer presses it.
     */
    fun useAction(grant: Grant?): UseAction? = when {
        grant == null -> null
        grant.you -> UseAction.SELECT
        else -> UseAction.JOIN
    }

    // ---- the decision the buyer is shown ------------------------------------

    /**
     * What may happen, and what would be left of the day's cap if it did.
     * The same rules the shim's gate applies (`TollgatePolicy`), so the
     * screen shows the decision the purchase will get rather than a promise
     * it might not keep.
     */
    fun decide(terms: Terms, packageId: String, budget: Budget): Decision {
        val pkg = terms.packages.firstOrNull { it.id == packageId }
            ?: return Decision(
                verdict = Verdict.NO_SUCH_PACKAGE,
                pkg = null,
                remainingAfterSat = budget.availableSat,
                reason = "the exit does not sell $packageId",
            )
        if (terms.paused) {
            return Decision(
                verdict = Verdict.PAUSED,
                pkg = pkg,
                remainingAfterSat = budget.availableSat,
                reason = "the exit is paused and sells nothing",
            )
        }
        if (pkg.sat > budget.availableSat) {
            return Decision(
                verdict = Verdict.OVER_CAP,
                pkg = pkg,
                remainingAfterSat = budget.availableSat,
                reason = "${pkg.sat} sat is over the ${budget.availableSat} sat left today",
            )
        }
        return Decision(
            verdict = Verdict.OK,
            pkg = pkg,
            remainingAfterSat = budget.availableSat - pkg.sat,
            reason = "",
        )
    }
}

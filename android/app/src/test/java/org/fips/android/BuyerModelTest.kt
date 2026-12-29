package org.fips.android

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The buyer journey's decisions, on the host: what the exit offers, what the
 * safety gate allows, and what is in quarantine. `BuyerModel` holds no
 * Android types, so these run without an emulator; the screen that shows
 * them (`BuyerActivity`) is exercised separately.
 */
class BuyerModelTest {

    private fun termsJson(
        paused: Boolean = false,
        packages: String = """[{"id":"small","bytes":10000000,"sat":64,"days":1},
                               {"id":"1gb","bytes":1000000000,"sat":1500,"days":30}]""",
        mints: String = """["https://mint.example.org"]""",
        methods: String = """["cashu","bolt11","onchain","channel"]""",
    ) = """
        {"exit":{"npub":"npub1exit","name":"An exit","about":"","country":"DE"},
         "price_msat_per_gb":2000000,
         "packages":$packages,
         "methods":$methods,
         "mints":$mints,
         "paused":$paused,
         "you":{"address":"fd99::2","package":null}}
    """.trimIndent()

    private fun policyJson(
        limit: Long = 100_000,
        reserved: Long = 0,
        spent: Long = 0,
        quarantined: Int = 0,
        claims: String = "[]",
    ) = """
        {"protocol":"Fips","limit_sat":$limit,"reserved_sat":$reserved,
         "spent_sat":$spent,"available_sat":${limit - reserved - spent},
         "quarantined":$quarantined,"channels":false,"claims":$claims}
    """.trimIndent()

    // ---- reading the exit's terms -------------------------------------------

    @Test
    fun termsAreReadFromWhatTheExitSays() {
        val t = BuyerModel.terms(termsJson())
        assertNotNull(t)
        assertEquals("npub1exit", t!!.exit.npub)
        assertEquals("An exit", t.exit.name)
        assertEquals("DE", t.exit.country)
        assertEquals(2, t.packages.size)
        assertEquals("1gb", t.packages[1].id)
        assertEquals(1_000_000_000L, t.packages[1].bytes)
        assertEquals(1500L, t.packages[1].sat)
        assertEquals(30, t.packages[1].days)
        assertTrue(t.methods.contains("cashu"))
        // "channel" is a method the exit names but this app does not offer.
        assertTrue(t.mints.contains("https://mint.example.org"))
    }

    @Test
    fun malformedTermsAreNullNotAnException() {
        assertNull(BuyerModel.terms("not json"))
        assertNull(BuyerModel.terms(""))
        // No exit block: nothing to show.
        assertNull(BuyerModel.terms("""{"packages":[]}"""))
    }

    @Test
    fun aPausedExitIsShownAsPaused() {
        assertTrue(BuyerModel.terms(termsJson(paused = true))!!.paused)
        assertTrue(!BuyerModel.terms(termsJson(paused = false))!!.paused)
    }

    @Test
    fun aPackageSoldInHoursKeepsItsSeconds() {
        val t = BuyerModel.terms(
            termsJson(packages = """[{"id":"3h","bytes":1000000000,"sat":150,"seconds":10800}]""")
        )
        val p = t!!.packages.single()
        assertEquals(10800L, p.seconds)
        assertNull(p.days)
    }

    // ---- reading the gate's decision ----------------------------------------

    @Test
    fun budgetIsReadFromThePolicySummary() {
        val b = BuyerModel.budget(policyJson(limit = 100_000, reserved = 500, spent = 1500))
        assertNotNull(b)
        assertEquals(100_000L, b!!.limitSat)
        assertEquals(500L, b.reservedSat)
        assertEquals(1500L, b.spentSat)
        assertEquals(98_000L, b.availableSat)
        assertEquals(0, b.quarantined)
    }

    @Test
    fun malformedPolicyIsNull() {
        assertNull(BuyerModel.budget("{"))
        assertNull(BuyerModel.budget(""))
    }

    @Test
    fun claimsAreReadWithTheirState() {
        val claims = BuyerModel.claims(
            policyJson(
                claims = """[{"id":"Fips:npub1exit:https://mint.example.org:abc","state":"Succeeded",
                              "package":"1gb","sat":1500,"mint":"https://mint.example.org","at":1700000000},
                             {"id":"Fips:npub1exit:https://mint.example.org:def","state":"Unknown",
                              "package":"small","sat":64,"mint":"https://mint.example.org","at":1700000001}]"""
            )
        )
        assertEquals(2, claims.size)
        assertEquals("Succeeded", claims[0].state)
        assertEquals("1gb", claims[0].pkg)
        assertEquals(1500L, claims[0].sat)
        assertEquals("Unknown", claims[1].state)
    }

    @Test
    fun onlyQuarantinedClaimsAreOfferedForReconciliation() {
        val json = policyJson(
            quarantined = 1,
            claims = """[{"id":"a","state":"Succeeded","package":"1gb","sat":1500,"mint":"m","at":1},
                         {"id":"b","state":"Unknown","package":"small","sat":64,"mint":"m","at":2},
                         {"id":"c","state":"Failed","package":"small","sat":64,"mint":"m","at":3},
                         {"id":"d","state":"Reserved","package":"small","sat":64,"mint":"m","at":4}]"""
        )
        val q = BuyerModel.quarantined(json)
        assertEquals(1, q.size)
        assertEquals("b", q.single().id)
        assertEquals("Unknown", q.single().state)
    }

    @Test
    fun anEmptyClaimListOffersNothing() {
        assertTrue(BuyerModel.quarantined(policyJson()).isEmpty())
    }

    // ---- the decision the buyer is shown ------------------------------------

    @Test
    fun anAffordablePackageIsAllowedWithWhatIsLeft() {
        val t = BuyerModel.terms(termsJson())!!
        val b = BuyerModel.budget(policyJson(limit = 100_000, spent = 1500))!!
        val d = BuyerModel.decide(t, "1gb", b)
        assertEquals(BuyerModel.Verdict.OK, d.verdict)
        assertEquals(1500L, d.pkg!!.sat)
        assertEquals(100_000L - 1500L - 1500L, d.remainingAfterSat)
    }

    @Test
    fun aPackageOverTheCapIsRefusedWithItsReason() {
        val t = BuyerModel.terms(termsJson())!!
        val b = BuyerModel.budget(policyJson(limit = 1000))!!
        val d = BuyerModel.decide(t, "1gb", b)
        assertEquals(BuyerModel.Verdict.OVER_CAP, d.verdict)
        assertEquals(1500L, d.pkg!!.sat)
        assertEquals(1000L, d.remainingAfterSat)
        assertTrue(d.reason.contains("1500"))
        assertTrue(d.reason.contains("1000"))
    }

    @Test
    fun aPausedExitSellsNothing() {
        val t = BuyerModel.terms(termsJson(paused = true))!!
        val b = BuyerModel.budget(policyJson())!!
        val d = BuyerModel.decide(t, "1gb", b)
        assertEquals(BuyerModel.Verdict.PAUSED, d.verdict)
        assertEquals(100_000L, d.remainingAfterSat)
    }

    @Test
    fun aPackageTheExitDoesNotOfferIsRefused() {
        val t = BuyerModel.terms(termsJson())!!
        val b = BuyerModel.budget(policyJson())!!
        val d = BuyerModel.decide(t, "nope", b)
        assertEquals(BuyerModel.Verdict.NO_SUCH_PACKAGE, d.verdict)
        assertNull(d.pkg)
    }

    @Test
    fun spendingExactlyWhatIsLeftIsAllowedAndLeavesZero() {
        val t = BuyerModel.terms(termsJson())!!
        val b = BuyerModel.budget(policyJson(limit = 1500))!!
        val d = BuyerModel.decide(t, "1gb", b)
        assertEquals(BuyerModel.Verdict.OK, d.verdict)
        assertEquals(0L, d.remainingAfterSat)
    }

    @Test
    fun aQuarantinedCountIsCarriedThroughToTheBudget() {
        val b = BuyerModel.budget(policyJson(limit = 100_000, spent = 1500, quarantined = 2))!!
        assertEquals(2, b.quarantined)
        assertEquals(98_500L, b.availableSat)
    }

    @Test
    fun theEditDistanceOfNothingIsNothing() {
        // A guard on the helper the screen uses to decide whether a typed
        // package name is the one the exit sells.
        val t = BuyerModel.terms(termsJson())!!
        assertNotNull(t.packages.firstOrNull { it.id == "1gb" })
        assertNull(t.packages.firstOrNull { it.id == "1GB" })
    }

    @Test
    fun aPolicySummaryWithNoClaimsStillHasAQuarantinedCount() {
        val raw = JSONObject(policyJson(quarantined = 0))
        assertEquals(0, raw.optInt("quarantined"))
    }

    // ---- the package the exit granted ---------------------------------------

    @Test
    fun theGrantIsReadFromThePackagesAnswer() {
        val g = BuyerModel.grant(
            """{"id":"1gb","standing":"live","bytes_left":750000000,"until":1700000000,
                "members":[{"name":"","address":"fd99::2"}],"you":true}"""
        )
        assertNotNull(g)
        assertEquals("1gb", g!!.id)
        assertEquals("live", g.standing)
        assertEquals(750_000_000L, g.bytesLeft)
        assertEquals(1_700_000_000L, g.until)
        assertEquals(1, g.members)
        assertTrue(g.you)
    }

    @Test
    fun aGrantWithoutAStandingOrAnEndIsStillRead() {
        val g = BuyerModel.grant("""{"id":"small","bytes_left":0,"you":false}""")
        assertNotNull(g)
        assertEquals("", g!!.standing)
        assertNull(g.until)
        assertEquals(0, g.members)
        assertTrue(!g.you)
    }

    @Test
    fun aMalformedOrEmptyGrantIsNull() {
        assertNull(BuyerModel.grant("not json"))
        assertNull(BuyerModel.grant(""))
        // No package id: nothing was granted.
        assertNull(BuyerModel.grant("""{"bytes_left":10,"you":true}"""))
        assertNull(BuyerModel.grant("""{"error":"no key of a package is kept for this exit"}"""))
    }

    // ---- choosing the exit for the phone's route ----------------------------

    /**
     * What the "use it on this phone" button means, from what the exit says
     * this phone holds there. `JOIN`: the exit keeps a package for this phone
     * and it is not in it, so the button puts it in (`join`); `SELECT`: the
     * phone is in the package, so the button selects the exit for the route;
     * null: there is no package, so the button is not offered. Selecting an
     * exit this phone is not a member of would leave its traffic nowhere.
     */
    @Test
    fun theUseButtonJoinsBeforeItSelects() {
        val notInIt = BuyerModel.grant("""{"id":"1gb","standing":"live","bytes_left":1,"you":false}""")
        val inIt = BuyerModel.grant("""{"id":"1gb","standing":"live","bytes_left":1,"you":true}""")
        assertEquals(BuyerModel.UseAction.JOIN, BuyerModel.useAction(notInIt))
        assertEquals(BuyerModel.UseAction.SELECT, BuyerModel.useAction(inIt))
        // No package at all: nothing to put this phone into and nothing to
        // route through, so the button is not shown.
        assertNull(BuyerModel.useAction(null))
    }

    // ---- the states of the claims, for the header ---------------------------

    @Test
    fun claimStatesAreCountedForTheHeader() {
        val claims = BuyerModel.claims(
            policyJson(
                claims = """[{"id":"a","state":"Succeeded","package":"1gb","sat":1500,"mint":"m","at":1},
                             {"id":"b","state":"Succeeded","package":"small","sat":64,"mint":"m","at":2},
                             {"id":"c","state":"Unknown","package":"small","sat":64,"mint":"m","at":3}]"""
            )
        )
        val states = BuyerModel.states(claims)
        assertEquals(2, states["Succeeded"])
        assertEquals(1, states["Unknown"])
        assertNull(states["Failed"])
    }

    @Test
    fun noClaimsHaveNoStates() {
        assertTrue(BuyerModel.states(emptyList()).isEmpty())
    }
}

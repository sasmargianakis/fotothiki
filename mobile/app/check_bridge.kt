package org.fotothiki

// Standalone JVM check. No Android device or storage needed.
fun main() {
    val sync = FakeSync()
    check(sizeText(32_235) == "32 KB" && sizeText(92_000_000) == "92.0 MB")
    check(sizeText(1_234_567_890) == "1.2 GB" && sizeText(18_000_000_000) == "18.0 GB")
    check(sizeText(205_000_000_000) == "205 GB" && sizeText(999) == "999 B")
    check(JoinSummary(downloadSize=100).fits)
    check(JoinSummary(downloadSize=100,freeSpace=100).fits)
    check(!JoinSummary(downloadSize=100,freeSpace=99).fits)
    val info = sync.kept()
    val skip = info.exclusions(setOf("Trips/Harbour","Trips","Trips/Coast"))
    check(skip == listOf("Trips"))
    check(info.keptBytes(skip) == 12_000_000_000L)
    check(sync.setKept(skip))
    check(sync.kept().folders.all { it.kept == !it.path.startsWith("Trips") })
    check(!sync.setKept(listOf("Missing")))
    check(sync.setKept(emptyList()))
    check(sync.kept().folders.all { it.kept })
    sync.example("tooBig")
    check(!sync.joinSummary().fits)
    sync.startJoin()
    check(sync.status().joinWaits)
    check(sync.setKept(listOf("Trips/Coast")))
    check(sync.joinSummary().fits && sync.joinSummary().download == 200)
    check(sync.kept().folders.single { it.path == "Trips/Harbour" }.kept)
    sync.startJoin()
    check(sync.status().state == "syncing")
    var freed: FreedResult? = null
    sync.freeSpace("Trips/Harbour") { freed = it }
    val report = checkNotNull(freed)
    check(report.files == 40 && report.kept.size == 2)
    println("Folder exclusions, join space and freed files passed.")
}

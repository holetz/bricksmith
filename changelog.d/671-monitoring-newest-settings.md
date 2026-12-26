**Fixed**: the history of the monitoring parameters lists the newest changes and says so when older ones were left out,
where a long settings table was read from its oldest row and the new changes were ignored in silence. The value in
effect and the proposals that wait are not limited by the length of the table. In the project portal, **Read again** on
any screen drops your cached monitoring reads. A dataset or model name with half a character no longer stops a screen or
leaves the alerts unread. A statement's time limit also refuses a result when a later chunk of it arrives after the
limit; a late result of one chunk is still returned, as before.

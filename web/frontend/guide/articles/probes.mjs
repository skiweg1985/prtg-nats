import { L } from '../lib/text.mjs'

export const probes = {
  id: 'probes',
  illustration: 'probes',
  illustrationAlt: L(
    'Eine Technikerin schließt an einem Standort eine kleine Probe an; eine Leitung führt zum zentralen Server.',
    'A technician connects a small probe at a site; a line leads to the central server.',
  ),
  title: L('Probes', 'Probes'),
  who: L(
    'Für Operatoren und Administratoren, die Probes betreuen: Zustand lesen, Probes einbinden, mit PRTG verknüpfen und wieder ausbinden.',
    'For operators and administrators looking after probes: reading their state, enrolling them, linking them to PRTG and unenrolling them again.',
  ),
  articles: [
    {
      slug: 'probe-status',
      title: L('Die Liste der Probes lesen', 'Reading the probe list'),
      short: L(
        'Welche Probe in Ordnung ist, welche nicht, und was du für mehrere Probes auf einmal tun kannst.',
        'Which probe is healthy, which is not, and what you can do for several probes at once.',
      ),
      lead: L(
        'Unter {ui:nav.probes} steht jede eingebundene Probe in einer Zeile; Probes, um die du dich kümmern musst, stehen oben. Von hier öffnest du eine Probe oder startest eine Aktion für mehrere Probes gleichzeitig.',
        'Under {ui:nav.probes} every enrolled probe has one row, the ones that need action first. From here you open a probe or start an action for several probes at once.',
      ),
      role: 'viewer',
      illustration: 'probes',
      illustrationAlt: L(
        'Eine Technikerin schließt an einem Standort eine kleine Probe an; eine Leitung führt zum zentralen Server.',
        'A technician connects a small probe at a site; a line leads to the central server.',
      ),
      keywords: L(
        'liste status zustand filter beeinträchtigt nicht erreichbar abweichungen helper mehrere auswahl',
        'list status state filter degraded unreachable deviations helper several selection bulk',
      ),
      appPaths: ['/probes'],
      body: L(
        `<h2>Spalten</h2>
<table>
<thead><tr><th>Spalte</th><th>Was dort steht</th></tr></thead>
<tbody>
<tr><td>{ui:probes.columns.name}</td><td>Der Name der Probe, darunter ihr NATS-Konto, wenn es anders heißt. {ui:probes.routes.tunnel} heißt: Management erreicht die Probe über den Tunnel.</td></tr>
<tr><td>{ui:probes.columns.host}</td><td>Die Adresse, unter der die Probe zuletzt erreicht wurde.</td></tr>
<tr><td>{ui:probes.columns.status}</td><td>Der Zustand und Kennzeichen wie PRTG: {ui:probes.prtg.pendingApproval}, {ui:probes.helperOutdated} für einen alten Probe-Helper oder {ui:status.job.running}, solange ein Job auf der Probe arbeitet.</td></tr>
<tr><td>{ui:probes.columns.version}</td><td>Die installierte Version von <code>prtgmpprobe</code>.</td></tr>
<tr><td>{ui:probes.columns.sensors}</td><td>Wie viele Sensoren auf der Probe ausgerollt sind.</td></tr>
<tr><td>{ui:probes.columns.deviations}</td><td>Wie oft die Probe vom gewünschten Zustand abweicht.</td></tr>
<tr><td>{ui:probes.columns.observed}</td><td>Wann die Plattform die Probe zuletzt abgefragt hat. Ein grauer Wert ist älter als ein paar Minuten.</td></tr>
</tbody>
</table>
<h2>Zustände</h2>
<table>
<thead><tr><th>Zustand</th><th>Bedeutung</th></tr></thead>
<tbody>
<tr><td>{ui:status.probe.healthy}</td><td>Dienst läuft, CA stimmt, NATS ist verbunden, keine Abweichung braucht Aufmerksamkeit.</td></tr>
<tr><td>{ui:status.probe.degraded}</td><td>Die Probe antwortet, aber etwas stimmt nicht: Dienst gestoppt, CA fehlt oder weicht ab, keine NATS-Verbindung oder Abweichungen.</td></tr>
<tr><td>{ui:status.probe.unreachable}</td><td>Die Verwaltung bekommt keine Antwort von der Probe. Ob sie trotzdem noch misst, zeigt ihre Seite.</td></tr>
<tr><td>{ui:status.probe.pending}, {ui:status.probe.enrolled}</td><td>Die Einbindung ist noch nicht fertig: Die Probe hat noch nicht geantwortet oder meldet noch keine Probe-Id.</td></tr>
</tbody>
</table>
<p>Mit {ui:probes.filters.prtgMissing} findest du nach der Einbindung alle Probes, für die PRTG keine Verbindung meldet. Ohne API-Zugriff siehst du hier stattdessen die Probes, deren Eintrag noch niemand bestätigt hat. Ein Klick auf die Probe zeigt dir den <a href="@link-to-prtg">{ui:probes.prtg.label}</a>.</p>`,
        `<h2>Columns</h2>
<table>
<thead><tr><th>Column</th><th>What it shows</th></tr></thead>
<tbody>
<tr><td>{ui:probes.columns.name}</td><td>The probe's name, with its NATS account below when that is different. {ui:probes.routes.tunnel} means management reaches the probe via the tunnel.</td></tr>
<tr><td>{ui:probes.columns.host}</td><td>The address the probe was last reached at.</td></tr>
<tr><td>{ui:probes.columns.status}</td><td>The state, plus marks such as PRTG: {ui:probes.prtg.pendingApproval}, {ui:probes.helperOutdated} for an old probe helper, or {ui:status.job.running} while a job is working on the probe.</td></tr>
<tr><td>{ui:probes.columns.version}</td><td>The installed version of <code>prtgmpprobe</code>.</td></tr>
<tr><td>{ui:probes.columns.sensors}</td><td>How many sensors are deployed on the probe.</td></tr>
<tr><td>{ui:probes.columns.deviations}</td><td>How many ways the probe differs from its desired state.</td></tr>
<tr><td>{ui:probes.columns.observed}</td><td>When the platform last asked the probe. A grey value is older than a few minutes.</td></tr>
</tbody>
</table>
<h2>States</h2>
<table>
<thead><tr><th>State</th><th>Meaning</th></tr></thead>
<tbody>
<tr><td>{ui:status.probe.healthy}</td><td>The service runs, the CA matches, NATS is connected, and no deviation needs attention.</td></tr>
<tr><td>{ui:status.probe.degraded}</td><td>The probe answers, but something is wrong: the service is stopped, the CA is missing or different, NATS is not connected, or there are deviations.</td></tr>
<tr><td>{ui:status.probe.unreachable}</td><td>Management gets no answer from the probe. Its page shows whether it is still measuring.</td></tr>
<tr><td>{ui:status.probe.pending}, {ui:status.probe.enrolled}</td><td>The enrollment has not finished: the probe has not answered yet, or reports no probe id yet.</td></tr>
</tbody>
</table>
<p>After enrollment, {ui:probes.filters.prtgMissing} shows probes for which PRTG has not reported a connection. Without API access, it shows probes whose registration has not been confirmed instead. Open a probe to see its <a href="@link-to-prtg">{ui:probes.prtg.label}</a>.</p>`,
      ),
      steps: [
        {
          title: L('Filtern und suchen', 'Filtering and searching'),
          text: L(
            '<p>Die Knöpfe über der Tabelle filtern nach Zustand, {ui:probes.filters.helperOutdated} oder {ui:probes.filters.deviations}; die Zahl daneben zählt die ganze Liste. Das Suchfeld findet eine Probe über ihren Namen, ihr NATS-Konto oder ihre Adresse. Filter und Suche stehen in der Adresse der Seite, du kannst die gefilterte Liste also als Link weitergeben.</p>',
            '<p>The buttons above the table filter by state, {ui:probes.filters.helperOutdated} or {ui:probes.filters.deviations}; the number beside each counts the whole list. The search field finds a probe by its name, its NATS account or its address. Filters and search are part of the page address, so you can pass the filtered list on as a link.</p>',
          ),
          image: 'probes-list',
          alt: L(
            'Die Liste der Probes mit Zustandsfiltern und einer ausgewählten Probe',
            'The probe list with state filters and one selected probe',
          ),
        },
        {
          title: L('Mehrere Probes auf einmal', 'Several probes at once'),
          text: L(
            '<p>Wähle Probes über die Kästchen am Zeilenanfang aus. Über der Tabelle erscheinen dann {ui:probes.refreshState}, {ui:sensors.deploy}, {ui:probes.updateHelper}, {ui:probes.configure} und {ui:probes.fixDeviations}, unter {ui:common.moreActions} außerdem {ui:probes.validate} und {ui:probes.installCa}. Eine Aktion wird nur angeboten, wenn sie auf mindestens eine ausgewählte Probe zutrifft.</p>',
            '<p>Select probes with the boxes at the start of each row. Above the table you then get {ui:probes.refreshState}, {ui:sensors.deploy}, {ui:probes.updateHelper}, {ui:probes.configure} and {ui:probes.fixDeviations}, and under {ui:common.moreActions} also {ui:probes.validate} and {ui:probes.installCa}. An action is only offered when it applies to at least one selected probe.</p>',
          ),
        },
        {
          title: L('Bestätigen und verfolgen', 'Confirming and following'),
          text: L(
            '<p>Bei mehr als einer Probe zeigt ein Dialog, welche Probes die Aktion trifft und welche außen vor bleiben; mit {ui:common.confirm} startet sie. Alles läuft als ein Job, eine Probe nach der anderen, und die Seite des Jobs öffnet sich.</p>',
            '<p>For more than one probe, a dialog shows which probes the action affects and which are left out; {ui:common.confirm} starts it. Everything runs as one job, one probe after another, and the job page opens.</p>',
          ),
        },
      ],
      notes: [
        L(
          'Als Betrachter kannst du den Zustand aktualisieren und eine Prüfung starten. Alles andere in der Auswahl braucht mindestens die Rolle Operator.',
          'As a viewer you can refresh the state and run a check. Everything else in the selection needs at least the operator role.',
        ),
        L(
          'Gibt es noch offene Einladungen, steht oben neben {ui:probes.enroll.action} ein Hinweis darauf. Er führt zum Assistenten, in dem du sie zurückziehen kannst.',
          'If invitations are still open, a note next to {ui:probes.enroll.action} at the top says so. It leads to the wizard, where you can revoke them.',
        ),
        L(
          'Kann die Plattform die Namen gerade nicht aus PRTG lesen, sagt eine Zeile über der Tabelle warum. Die Probes stehen dann unter dem Namen bei der Einbindung in der Liste.',
          'If the platform cannot read the names from PRTG right now, a line above the table says why. The probes are then listed under their enrollment name.',
        ),
      ],
      related: ['probe-details', 'enroll-a-probe', 'deploy-sensors', 'follow-jobs'],
    },
    {
      slug: 'enroll-a-probe',
      title: L('Eine Probe einbinden', 'Enrolling a probe'),
      short: L(
        'Eine Einladung erzeugen, einen Befehl auf der Probe ausführen und die Probe in PRTG genehmigen.',
        'Create an invitation, run one command on the probe and approve the probe in PRTG.',
      ),
      lead: L(
        'Die Probe bindet sich selbst ein: Du erzeugst hier einen Befehl mit einer einmaligen Einladung und führst ihn auf dem Linux-System aus. Den Rest übernimmt die Plattform, bis auf zwei Schritte in PRTG.',
        'The probe enrolls itself: you create a command carrying a single-use invitation here and run it on the Linux system. The platform does the rest, except for two steps in PRTG.',
      ),
      role: 'administrator',
      keywords: L(
        'hinzufügen neu einladung befehl access key genehmigen wireguard',
        'add new invitation command access key approve wireguard',
      ),
      appPaths: ['/probes/new'],
      steps: [
        {
          title: L('Die Probe beschreiben', 'Describe the probe'),
          text: L(
            '<p>Öffne {ui:nav.probes} und wähle {ui:probes.enroll.action}. Trag bei {ui:probes.enroll.fields.account} einen Namen wie <code>probe-berlin-01</code> ein: Unter ihm erscheint die Probe hier und in PRTG, und so heißt auch ihr NATS-Konto.</p>',
            '<p>Open {ui:nav.probes} and choose {ui:probes.enroll.action}. Enter a name such as <code>probe-berlin-01</code> under {ui:probes.enroll.fields.account}: the probe appears under it here and in PRTG, and its NATS account gets the same name.</p>',
          ),
        },
        {
          title: L('Weitere Optionen', 'More options'),
          text: L(
            '<p>Unter {ui:probes.enroll.moreOptions} stehen {ui:probes.enroll.fields.probeName}, {ui:probes.enroll.fields.ttl} (15 Minuten bis 24 Stunden) und {ui:probes.enroll.fields.installPackage}. Ist das Overlay eingeschaltet, gibt es zusätzlich {ui:probes.enroll.fields.overlayBootstrap} für einen Standort ohne eigenes VPN. Mit {ui:probes.enroll.step1.submit} entsteht die Einladung; auf der Probe passiert dabei noch nichts.</p>',
            '<p>{ui:probes.enroll.moreOptions} holds {ui:probes.enroll.fields.probeName}, {ui:probes.enroll.fields.ttl} (15 minutes up to 24 hours) and {ui:probes.enroll.fields.installPackage}. When the overlay is on, there is also {ui:probes.enroll.fields.overlayBootstrap} for a site without its own VPN. {ui:probes.enroll.step1.submit} creates the invitation; nothing happens on the probe yet.</p>',
          ),
        },
        {
          title: L('Den Befehl auf der Probe ausführen', 'Run the command on the probe'),
          text: L(
            '<p>Kopiere den Befehl und führe ihn auf der Probe als Benutzer mit sudo-Recht aus. Er prüft die heruntergeladene CA-Datei, richtet den Management-Zugang ein und meldet sich zurück. Den {ui:probes.enroll.step2.caFingerprint} unter dem Befehl kannst du mit dem der CA unter {ui:nav.certificates} vergleichen oder auf dem Server mit <code>sudo ./prtg-nats ca-info</code>, das denselben Wert in Großbuchstaben mit Doppelpunkten ausgibt. Hast du {ui:probes.enroll.fields.overlayBootstrap} gewählt, stehen davor zwei weitere Befehle, die du der Reihe nach ausführst: {ui:probes.enroll.step2.steps.install_wireguard.title} und {ui:probes.enroll.step2.steps.build_tunnel.title}.</p>',
            '<p>Copy the command and run it on the probe as a user who can sudo. It verifies the downloaded CA file, sets up management access and reports back. You can compare the {ui:probes.enroll.step2.caFingerprint} below the command with the CA entry under {ui:nav.certificates}, or on the server with <code>sudo ./prtg-nats ca-info</code>, which prints the same value in upper case with colons. If you chose {ui:probes.enroll.fields.overlayBootstrap}, two more commands come first, run in order: {ui:probes.enroll.step2.steps.install_wireguard.title} and {ui:probes.enroll.step2.steps.build_tunnel.title}.</p>',
          ),
          image: 'probes-enroll-command',
          alt: L(
            'Der zweite Schritt des Assistenten mit dem Befehl, dem CA-Fingerabdruck und der Restlaufzeit',
            'The second step of the wizard with the command, the CA fingerprint and the remaining validity',
          ),
        },
        {
          title: L('Zusehen, wie die Plattform übernimmt', 'Watch the platform take over'),
          text: L(
            '<p>Sobald sich die Probe meldet, zeigt der Assistent unter {ui:probes.enroll.step3.title} den Job mit seinem Protokoll. {ui:probes.enroll.step3.doneTitle} bestätigt die Einrichtung auf dem Host. Den {ui:probes.prtg.label} siehst du im Assistenten, im Job und auf der Seite der Probe, sobald sie in der Liste steht.</p>',
            '<p>As soon as the probe reports in, the wizard shows the job and its log under {ui:probes.enroll.step3.title}. {ui:probes.enroll.step3.doneTitle} confirms setup on the host. Once the probe is listed, check {ui:probes.prtg.label} in the wizard, on the job page or on the probe page.</p>',
          ),
        },
        {
          title: L('Den Access Key in PRTG eintragen', 'Add the access key in PRTG'),
          text: L(
            '<p>Bei einer neuen 3.x-Probe wählst du neben {ui:probes.accessKey} auf einer dieser Seiten {ui:common.reveal} und bestätigst mit {ui:probes.accessKeyShow}. Die Anzeige wird im Audit festgehalten. Trag den Key im PRTG-Core unter {ui:probes.accessKeyPrtgPath} als neue Zeile ein. Eine 4.x-Probe verwendet stattdessen einen PRTG Access Token.</p>',
            '<p>For a new 3.x probe, choose {ui:common.reveal} next to {ui:probes.accessKey} on any of these pages and confirm with {ui:probes.accessKeyShow}. The disclosure is recorded in the audit. Add the key as a new line under {ui:probes.accessKeyPrtgPath} in the PRTG core. A 4.x probe uses a PRTG access token instead.</p>',
          ),
        },
        {
          title: L('Die Probe in PRTG genehmigen', 'Approve the probe in PRTG'),
          text: L(
            '<p>Genehmige die Verbindungsanfrage in PRTG mit <i>Approve</i>, nicht mit <i>Approve and auto-discover</i>. Prüfe mit API-Zugriff, ob der {ui:probes.prtg.label} auf {ui:probes.prtg.connected} wechselt. Ohne API-Zugriff bestätigst du die Genehmigung mit {ui:probes.prtg.markDone}. Mit {ui:probes.enroll.step3.toDeploy} gelangst du zum Reiter {ui:probes.tabs.sensors} der Probe.</p>',
            '<p>Approve the request in PRTG with <i>Approve</i>, not <i>Approve and auto-discover</i>. With API access, check that {ui:probes.prtg.label} changes to {ui:probes.prtg.connected}. Without API access, confirm approval with {ui:probes.prtg.markDone}. Choose {ui:probes.enroll.step3.toDeploy} to open the probe’s {ui:probes.tabs.sensors} tab.</p>',
          ),
        },
      ],
      notes: [
        L(
          'Behandle den Befehl wie ein Passwort: Bis er benutzt ist oder abläuft, kann jeder damit einen Host unter diesem Konto einbinden. Mit {ui:probes.enroll.step2.revoke} machst du ihn sofort unbrauchbar.',
          'Treat the command like a password: until it is used or expires, anyone can enroll a host under this account with it. {ui:probes.enroll.step2.revoke} makes it useless at once.',
        ),
        L(
          'Der Befehl ist nur beim Erzeugen sichtbar. Offene Einladungen stehen oben im Assistenten unter {ui:probes.enroll.open.title}; dort kannst du sie mit {ui:probes.enroll.open.revoke} zurückziehen oder mit {ui:probes.enroll.open.reissue} durch einen neuen Befehl ersetzen.',
          'The command is only visible when it is created. Open invitations are listed at the top of the wizard under {ui:probes.enroll.open.title}; there you can {ui:probes.enroll.open.revoke} them or replace them with a new command using {ui:probes.enroll.open.reissue}.',
        ),
        L(
          'Gehört der Name zu einer schon eingebundenen Probe, bindest du sie erneut ein. Probe-Id und Access Key bleiben dabei erhalten, PRTG sieht dieselbe Probe.',
          'If the name belongs to a probe that is already enrolled, you enroll it again. Its probe id and access key stay the same, and PRTG sees the same probe.',
        ),
        L(
          'Bricht die Einbindung ab, zeigt das Protokoll, wo. War die Ursache vorübergehend, wiederhole den Job; muss der Befehl erneut laufen, erzeuge eine neue Einladung.',
          'If the enrollment stops, the log shows where. If the cause was temporary, retry the job; if the command has to run again, create a new invitation.',
        ),
        L(
          'Kommt die Einbindung über die Oberfläche nicht in Frage, geht sie auch <a href="@command-line">auf der Kommandozeile</a> oder <a href="@manual-probe-install">von Hand</a>.',
          'If enrolling from the interface is not an option, it also works <a href="@command-line">on the command line</a> or <a href="@manual-probe-install">by hand</a>.',
        ),
      ],
      related: ['link-to-prtg', 'probe-details', 'deploy-sensors', 'overlay'],
    },
    {
      slug: 'probe-details',
      title: L('Die Seite einer Probe', 'A probe\'s page'),
      short: L(
        'Wie die Plattform die Probe erreicht, was auf ihr läuft, wo sie abweicht, und welche Aktionen es gibt.',
        'How the platform reaches the probe, what runs on it, where it differs, and which actions there are.',
      ),
      lead: L(
        'Ein Klick auf eine Zeile in {ui:nav.probes} öffnet die Seite der Probe. Oben stehen ihr Name, ihr Zustand und die Aktionen, darunter vier Reiter.',
        'Clicking a row in {ui:nav.probes} opens the probe\'s page. At the top are its name, its state and the actions, with four tabs below.',
      ),
      role: 'viewer',
      keywords: L(
        'detail tunnel standortadresse rückkanal abweichungen diagnose helper konfiguration ca access key',
        'detail tunnel site address return channel deviations diagnostics helper configuration ca access key',
      ),
      appPaths: ['/probes/*'],
      unnumbered: true,
      steps: [
        {
          title: L('Kopf und Aktionen', 'Header and actions'),
          text: L(
            `<p>Unter dem Namen steht das NATS-Konto, wenn es anders heißt. Die Aktionen:</p>
<table>
<thead><tr><th>Aktion</th><th>Was sie tut</th><th>Rolle</th></tr></thead>
<tbody>
<tr><td>{ui:probes.refreshState}</td><td>fragt die Probe jetzt ab</td><td>Betrachter</td></tr>
<tr><td>{ui:probes.validate}</td><td>sammelt alles, was die Probe über sich sagen kann, in einem Job</td><td>Betrachter</td></tr>
<tr><td>{ui:probes.configure}</td><td>schreibt die Konfiguration neu und startet den Probe-Dienst neu</td><td>Operator</td></tr>
<tr><td>{ui:probes.installCa}</td><td>installiert die CA des NATS-Servers erneut</td><td>Operator</td></tr>
<tr><td>{ui:probes.updateHelper}</td><td>ersetzt den Probe-Helper durch die Version dieser Plattform</td><td>Operator</td></tr>
<tr><td>{ui:probes.unenroll}</td><td>siehe <a href="@unenroll-a-probe">Eine Probe ausbinden</a></td><td>Administrator</td></tr>
</tbody>
</table>
<p>Oben steht {ui:probes.refreshState}. Die übrigen Aktionen findest du unter {ui:common.moreActions}. Ist der Helper veraltet, steht {ui:probes.updateHelper} zusätzlich im Hinweis darüber.</p>
<p>{ui:probes.configure} zeigt dir zuerst die betroffene Probe und den Hinweis zum Neustart. Erst wenn du bestätigst, startet der Job und du siehst seinen Verlauf. Das gilt auch für Probes ohne Abweichungen.</p>`,
            `<p>The NATS account is shown below the name when it is different. The actions:</p>
<table>
<thead><tr><th>Action</th><th>What it does</th><th>Role</th></tr></thead>
<tbody>
<tr><td>{ui:probes.refreshState}</td><td>asks the probe now</td><td>Viewer</td></tr>
<tr><td>{ui:probes.validate}</td><td>collects everything the probe can say about itself in one job</td><td>Viewer</td></tr>
<tr><td>{ui:probes.configure}</td><td>rewrites the configuration and restarts the probe service</td><td>Operator</td></tr>
<tr><td>{ui:probes.installCa}</td><td>installs the NATS server's CA again</td><td>Operator</td></tr>
<tr><td>{ui:probes.updateHelper}</td><td>replaces the probe helper with this platform's version</td><td>Operator</td></tr>
<tr><td>{ui:probes.unenroll}</td><td>see <a href="@unenroll-a-probe">Unenrolling a probe</a></td><td>Administrator</td></tr>
</tbody>
</table>
<p>{ui:probes.refreshState} is at the top. Find the other actions under {ui:common.moreActions}. When the helper is outdated, its notice also offers {ui:probes.updateHelper}.</p>
<p>{ui:probes.configure} shows the target probe and a restart warning first, even if there are no deviations. Confirm to start the job and open its log.</p>`,
          ),
        },
        {
          title: L('Hinweise über den Reitern', 'Notices above the tabs'),
          text: L(
            `<p>Bei {ui:probes.fault.unreachableTitle} oder {ui:probes.fault.managementOnlyTitle} zeigt dir {ui:probes.fault.lastReached}, wann und über welchen Weg die Probe zuletzt geantwortet hat. {ui:probes.fault.lastAttempt} nennt den Zeitpunkt der letzten Zustandsprüfung. Mit {ui:probes.refreshState} fragst du erneut an.</p>
<p>Bei {ui:probes.fault.managementOnlyTitle} ist die Probe über NATS noch verbunden und misst weiter. {ui:probes.fault.datedTitle} steht über Werten, die älter als ein paar Minuten sind, {ui:probes.helperOutdatedTitle} vor dem nächsten Job, der daran scheitern würde.</p>`,
            `<p>When you see {ui:probes.fault.unreachableTitle} or {ui:probes.fault.managementOnlyTitle}, {ui:probes.fault.lastReached} shows when the probe last answered and over which route. {ui:probes.fault.lastAttempt} gives the time of the last state check. Choose {ui:probes.refreshState} to try again.</p>
<p>{ui:probes.fault.managementOnlyTitle} means the probe is still connected over NATS and keeps measuring. {ui:probes.fault.datedTitle} sits above values older than a few minutes, {ui:probes.helperOutdatedTitle} ahead of the next job that would fail on it.</p>`,
          ),
        },
        {
          title: L('Übersicht: Identität und Wege', 'Overview: identity and routes'),
          text: L(
            `<p>Die Karte {ui:probes.identity} sagt, wer die Probe ist und wie sie erreicht wird:</p>
<ul>
<li>{ui:probes.natsUser}: das Konto, mit dem die Probe sich mit NATS verbindet. Als Administrator zeigst du mit {ui:probes.account.showPassword} sein Passwort an oder wechselst es mit {ui:credentials.rotate} unter {ui:common.moreActions}.</li>
<li>{ui:probes.prtg.label}: die Verbindung zu PRTG und das <a href="@link-to-prtg">verknüpfte Objekt</a>. Ohne API-Zugriff kannst du den Eintrag bestätigen oder mit {ui:probes.prtg.markUndone} die Bestätigung zurücknehmen.</li>
<li>{ui:probes.probeId}: die feste Kennung der Probe. Sie ändert sich nie, auch nicht bei einer erneuten Einbindung.</li>
<li>{ui:probes.routes.management}: {ui:probes.routes.tunnel} oder {ui:probes.routes.site}, mit Adresse und Zeitpunkt der letzten Antwort. Antwortet der Tunnel, steht die Standortadresse als Rückfall darunter.</li>
<li>{ui:probes.routes.nats}: {ui:probes.routes.tunnel} oder {ui:probes.routes.direct}.</li>
<li>{ui:probes.overlay}: der Modus der Probe im Overlay, falls es eingeschaltet ist; {ui:probes.overlayAdd} und {ui:infrastructure.overlay.actions.mode} brauchen die Rolle Operator.</li>
<li>{ui:probes.accessKey}: {ui:common.reveal} zeigt den Key für PRTG und hält das im Audit fest.</li>
</ul>`,
            `<p>The {ui:probes.identity} card says who the probe is and how it is reached:</p>
<ul>
<li>{ui:probes.natsUser}: the account the probe connects to NATS with. As an administrator, {ui:probes.account.showPassword} shows its password and {ui:credentials.rotate} under {ui:common.moreActions} changes it.</li>
<li>{ui:probes.prtg.label}: the connection to PRTG and the <a href="@link-to-prtg">linked object</a>. Without API access you can confirm registration or use {ui:probes.prtg.markUndone} to undo it.</li>
<li>{ui:probes.probeId}: the probe's fixed identifier. It never changes, not even when the probe is enrolled again.</li>
<li>{ui:probes.routes.management}: {ui:probes.routes.tunnel} or {ui:probes.routes.site}, with the address and the time of the last answer. When the tunnel answers, the site address is shown below as the fallback.</li>
<li>{ui:probes.routes.nats}: {ui:probes.routes.tunnel} or {ui:probes.routes.direct}.</li>
<li>{ui:probes.overlay}: the probe's mode on the overlay, if the overlay is on; {ui:probes.overlayAdd} and {ui:infrastructure.overlay.actions.mode} need the operator role.</li>
<li>{ui:probes.accessKey}: {ui:common.reveal} shows the key for PRTG and records that in the audit.</li>
</ul>`,
          ),
          image: 'probes-detail-overview',
          alt: L(
            'Der Reiter Übersicht mit den Karten Identität und Tatsächlicher Zustand',
            'The Overview tab with the Identity and Actual state cards',
          ),
        },
        {
          title: L('Übersicht: Zustand und Rückkanal', 'Overview: state and return channel'),
          text: L(
            '<p>{ui:probes.actualState} zeigt, was die Probe zuletzt gemeldet hat: {ui:probes.columns.service}, Paket, {ui:probes.columns.nats}, NATS-CA und {ui:probes.helper}. Der {ui:probes.returnChannel.label} zeigt, wann die Probe zuletzt Sensor-Logs geliefert hat, wie voll ihr Puffer ist und ob es Lücken gab. Ist er {ui:probes.returnChannel.silent}, sein Zertifikat abgelaufen oder gab es in den letzten 24 Stunden eine Lücke, startet {ui:probes.returnChannel.repair} (Operator) die Reparatur.</p>',
            '<p>{ui:probes.actualState} shows what the probe last reported: {ui:probes.columns.service}, package, {ui:probes.columns.nats}, NATS CA and {ui:probes.helper}. The {ui:probes.returnChannel.label} shows when the probe last delivered sensor logs, how full its buffer is and whether there were gaps. When it is {ui:probes.returnChannel.silent}, its certificate has expired, or there was a gap in the last 24 hours, {ui:probes.returnChannel.repair} (operator) starts the repair.</p>',
          ),
        },
        {
          title: L('Sensoren', 'Sensors'),
          text: L(
            '<p>Der Reiter {ui:probes.tabs.sensors} listet jeden Sensor mit gewünschter und installierter Version und unter {ui:probeSensor.last24h} einem kleinen Balken mit der Erfolgsquote; ein Klick auf die Zeile öffnet die Seite des Sensors mit seiner Zeitleiste. {ui:probes.deploySensor} und {ui:sensors.updateOnProbe} rollen aus, {ui:sensors.remove} unter {ui:common.moreActions} nimmt einen Sensor von der Probe (beides Operator). Darunter stehen die {ui:probes.variants.title}, die {ui:probes.iperf.title} mit {ui:probes.iperf.assign} und, für Funk-Sensoren, die {ui:probes.interfaces.title} mit {ui:probes.interfaces.reserve} und {ui:probes.interfaces.release}. Wie eine Probe einen <a href="@endpoint-credentials">Messpunkt bekommt</a>, steht beim Messpunkt.</p>',
            '<p>The {ui:probes.tabs.sensors} tab lists every sensor with its desired and installed version and, under {ui:probeSensor.last24h}, a small bar with its success rate; clicking the row opens the sensor’s page with its timeline. {ui:probes.deploySensor} and {ui:sensors.updateOnProbe} deploy, {ui:sensors.remove} under {ui:common.moreActions} takes a sensor off the probe (both operator). Below are the {ui:probes.variants.title}, the {ui:probes.iperf.title} with {ui:probes.iperf.assign} and, for wireless sensors, the {ui:probes.interfaces.title} with {ui:probes.interfaces.reserve} and {ui:probes.interfaces.release}. How a probe <a href="@endpoint-credentials">gets an endpoint</a> is described with the endpoints.</p>',
          ),
        },
        {
          title: L('Übersicht: Abweichungen', 'Overview: deviations'),
          text: L(
            '<p>Weicht die Probe vom gewünschten Zustand ab, steht oben in der {ui:probes.tabs.overview} der Abschnitt {ui:probes.deviationsTitle}. Er nennt jede Abweichung und jeweils, was dagegen hilft. Darunter steht je betroffenem Wert, was auf der Probe ist ({ui:deviations.actual}) und was sein soll ({ui:deviations.expected}). Nur SHA-256-Fingerabdrücke sind gekürzt; den vollen Wert zeigt der Mauszeiger. Ist einer Probe eine Variante oder ein Messpunkt zugewiesen, den es nicht mehr gibt, nennt der Abschnitt ihn beim Namen. Passt alles, fehlt der Abschnitt. {ui:probes.fixDeviations} zeigt zuerst unter {ui:probes.planPreview}, was passieren würde; erst {ui:probes.executePlan} startet den Job (Operator). Grau markierte Abweichungen sind nur zur Information und verschwinden nicht von selbst.</p>',
            '<p>When the probe differs from its desired state, the {ui:probes.deviationsTitle} section sits at the top of the {ui:probes.tabs.overview}. It names each deviation and what fixes it. Below that, each affected value shows what is on the probe ({ui:deviations.actual}) and what it should be ({ui:deviations.expected}). Only SHA-256 fingerprints are shortened; hover for the full value. When a probe is assigned a variant or endpoint that no longer exists, the section names it. When everything matches, the section is not there. {ui:probes.fixDeviations} first shows what would happen under {ui:probes.planPreview}; only {ui:probes.executePlan} starts the job (operator). Deviations marked in grey are for information only and do not clear by themselves.</p>',
          ),
        },
        {
          title: L('Diagnose', 'Diagnostics'),
          text: L(
            '<p>Der Reiter {ui:probes.tabs.diagnostics} zeigt Hostname, Pfad der Konfigurationsdatei, den vollständigen Fingerabdruck der NATS-CA und unter {ui:probes.diag.errorDetails} die Meldung, mit der die letzte Abfrage gescheitert ist.</p>',
            '<p>The {ui:probes.tabs.diagnostics} tab shows the host name, the path of the configuration file, the full NATS CA fingerprint and, under {ui:probes.diag.errorDetails}, the message the last query failed with.</p>',
          ),
        },
      ],
      notes: [
        L(
          'Der gewählte Reiter steht in der Adresse der Seite. Nach einem Job landest du wieder dort, wo du warst, und {ui:probes.title} oben links führt zur Liste mit denselben Filtern zurück.',
          'The selected tab is part of the page address. After a job you land back where you were, and {ui:probes.title} at the top left returns to the list with the same filters.',
        ),
      ],
      related: ['probe-status', 'link-to-prtg', 'deploy-sensors', 'sensor-logs', 'overlay'],
    },
    {
      slug: 'link-to-prtg',
      title: L('Eine Probe mit PRTG verknüpfen', 'Linking a probe to PRTG'),
      short: L(
        'Den PRTG-Status prüfen und bei mehreren Treffern die richtige Probe auswählen.',
        'Check the PRTG status and choose the right probe when several names match.',
      ),
      lead: L(
        'Die Plattform verknüpft Probes automatisch, wenn der Name bei der Einbindung hier und in PRTG auf jeweils genau eine freie Probe passt. Die Verknüpfung gilt für die Objekt-Id und bleibt erhalten, wenn du die Probe in PRTG umbenennst.',
        'The platform links probes automatically when the enrollment name matches exactly one unlinked probe here and one available probe in PRTG. The link uses the object id and survives a rename in PRTG.',
      ),
      role: 'operator',
      keywords: L(
        'prtg name objekt-id umbenennen verknüpfung anzeigename',
        'prtg name object id rename link display name',
      ),
      body: L(
        `<h2>Welcher Name wo steht</h2>
<table>
<thead><tr><th>Begriff</th><th>Was er ist</th></tr></thead>
<tbody>
<tr><td>Probe-Id</td><td>Die Kennung der Probe. Sie ändert sich nie und identifiziert die Probe.</td></tr>
<tr><td>NATS-Konto</td><td>Der Name, den du bei der Einbindung eingetragen hast. Unter ihm kennen Shell, Jobs und NATS die Probe.</td></tr>
<tr><td>Name bei der Einbindung</td><td>Der Name, mit dem sich die Probe bei PRTG zum ersten Mal gemeldet hat. Er ist gleich dem NATS-Konto, außer bei der Einbindung war {ui:probes.enroll.fields.probeName} ausgefüllt.</td></tr>
<tr><td>Name in PRTG</td><td>Wie PRTG die Probe heute nennt, gelesen über die Verknüpfung.</td></tr>
</tbody>
</table>
<p>Die Oberfläche zeigt eine Probe immer unter genau einem Namen: verknüpft unter ihrem Namen in PRTG, sonst unter dem Namen bei der Einbindung.</p>`,
        `<h2>Which name appears where</h2>
<table>
<thead><tr><th>Term</th><th>What it is</th></tr></thead>
<tbody>
<tr><td>Probe id</td><td>The probe's identifier. It never changes and identifies the probe.</td></tr>
<tr><td>NATS account</td><td>The name you entered at enrollment. Shell, jobs and NATS know the probe by it.</td></tr>
<tr><td>Enrollment name</td><td>The name the probe first announced to PRTG. It equals the NATS account unless {ui:probes.enroll.fields.probeName} was filled in at enrollment.</td></tr>
<tr><td>Name in PRTG</td><td>What PRTG calls the probe today, read through the link.</td></tr>
</tbody>
</table>
<p>The interface always shows a probe under exactly one name: under its name in PRTG once it is linked, otherwise under its enrollment name.</p>`,
      ),
      steps: [
        {
          text: L(
            '<p>Öffne unter {ui:probes.tabs.overview} die Karte {ui:probes.identity}. Steht beim {ui:probes.prtg.label} der Hinweis {ui:probes.prtg.ambiguous} oder {ui:probes.prtg.notFound}, wähle {ui:probes.prtgName.link}. Ist noch ein altes Objekt verknüpft, wähle unter {ui:common.moreActions} den Eintrag {ui:probes.prtgName.relink}.</p>',
            '<p>On the {ui:probes.tabs.overview} tab, find {ui:probes.prtg.label} under {ui:probes.identity}. For {ui:probes.prtg.ambiguous} or {ui:probes.prtg.notFound}, choose {ui:probes.prtgName.link}. If an old object is still linked, choose {ui:common.moreActions} › {ui:probes.prtgName.relink}.</p>',
          ),
        },
        {
          text: L(
            '<p>Der Dialog {ui:probes.prtgName.dialogTitle} zeigt alle Probes in PRTG, die hier noch keiner anderen Probe zugeordnet sind. Vergleiche bei gleichen Namen die Objekt-Id mit der Adresse der Probe in PRTG.</p>',
            '<p>The {ui:probes.prtgName.dialogTitle} dialog lists PRTG probes not yet linked to another probe here. If names match, compare the object id with the address of the probe in PRTG.</p>',
          ),
          image: 'probes-link-dialog',
          alt: L(
            'Die Auswahl zwischen zwei gleichnamigen Probes in PRTG',
            'Choosing between two probes with the same name in PRTG',
          ),
          narrow: true,
        },
        {
          text: L(
            '<p>Steht die Probe nicht in der Liste, trag bei {ui:probes.prtgName.manual} die Zahl ein: Öffne die Probe in PRTG, ihre Adresse endet auf <code>id=</code> und diese Zahl. Bestätige mit {ui:probes.prtgName.link}.</p>',
            '<p>If the probe is not in the list, enter the number under {ui:probes.prtgName.manual}: open the probe in PRTG, its address ends in <code>id=</code> followed by that number. Confirm with {ui:probes.prtgName.link}.</p>',
          ),
        },
      ],
      after: L(
        '<p>Unter {ui:probes.prtg.label} siehst du jetzt die Objekt-Id und den Verbindungsstatus. Mit {ui:probes.prtg.open} gelangst du zur Probe in PRTG. Bei {ui:probes.prtg.pendingApproval} genehmigst du sie dort. Bei {ui:probes.prtg.disconnected} prüfst du den Dienst auf der Probe.</p>',
        '<p>The {ui:probes.prtg.label} row now shows the object id and connection status. Choose {ui:probes.prtg.open} to go to the probe in PRTG. For {ui:probes.prtg.pendingApproval}, approve it there. For {ui:probes.prtg.disconnected}, check the service on the probe.</p>',
      ),
      notes: [
        L(
          'Die Verknüpfung braucht einen <a href="@connect-prtg-core">angebundenen PRTG-Core</a> mit Adresse und API-Token. Ohne ihn fehlt der Knopf {ui:probes.prtgName.link}.',
          'The link needs a <a href="@connect-prtg-core">connected PRTG core</a> with a URL and an API token. Without it, the {ui:probes.prtgName.link} button is missing.',
        ),
        L(
          'In PRTG ändert die Verknüpfung nichts. Die Plattform liest dort nur.',
          'The link changes nothing in PRTG. The platform only reads there.',
        ),
        L(
          'Mit {ui:common.moreActions} › {ui:probes.prtgName.unlink} löst du die Verknüpfung. Die Plattform verknüpft diese Probe nicht mehr automatisch mit demselben Objekt. Du kannst es jederzeit wieder auswählen.',
          'Choose {ui:common.moreActions} › {ui:probes.prtgName.unlink} to remove the link. The platform will no longer link this probe to the same object automatically. You can still select it manually.',
        ),
        L(
          '{ui:probes.prtg.unknown} heißt, dass die Plattform noch keinen Status aus PRTG lesen konnte. Ist PRTG später nicht erreichbar oder lehnt das API-Token ab, siehst du den letzten bekannten Status und wie alt er ist.',
          '{ui:probes.prtg.unknown} means the platform has not yet read a status from PRTG. If PRTG later becomes unreachable or rejects the API token, you still see the last known status and its age.',
        ),
      ],
      related: ['connect-prtg-core', 'enroll-a-probe', 'probe-details'],
    },
    {
      slug: 'unenroll-a-probe',
      title: L('Eine Probe ausbinden', 'Unenrolling a probe'),
      short: L(
        'Eine Probe aus der Verwaltung nehmen und auf Wunsch Sensoren und Probe-Software mit entfernen.',
        'Take a probe out of management and, if you choose, remove its sensors and the probe software as well.',
      ),
      lead: L(
        'Wird eine Probe nicht mehr gebraucht, bindest du sie aus. Die Plattform nimmt ihr den Management-Zugang und das NATS-Konto; was sonst auf dem Host bleibt, entscheidest du im Dialog.',
        'When a probe is no longer needed, you unenroll it. The platform takes away its management access and its NATS account; what else stays on the host is up to you in the dialog.',
      ),
      role: 'administrator',
      keywords: L(
        'ausbinden entfernen löschen stilllegen deinstallieren',
        'unenroll remove delete retire uninstall',
      ),
      steps: [
        {
          text: L(
            '<p>Öffne die Probe und wähle oben unter {ui:common.moreActions} den Eintrag {ui:probes.unenroll}.</p>',
            '<p>Open the probe and choose {ui:probes.unenroll} under {ui:common.moreActions} at the top.</p>',
          ),
        },
        {
          text: L(
            '<p>Entscheide, was zusätzlich geht. {ui:probes.cleanup.removeSensors} nimmt alle Sensoren samt Diensten, sudo-Regeln, Konfiguration und Zugangsdaten von der Probe. {ui:probes.cleanup.uninstallMpp} entfernt <code>prtgmpprobe</code>, seine Konfiguration mit der NATS-CA und die Paketquelle. Beides ist anfangs aus. <a href="@trusted-cas">Vertrauenswürdige CAs</a> bleiben auf dem Host; nimm sie vorher von der Probe, wenn sie dort nicht mehr gelten sollen.</p>',
            '<p>Decide what goes as well. {ui:probes.cleanup.removeSensors} takes every sensor off the probe, with its services, sudo rules, configuration and credentials. {ui:probes.cleanup.uninstallMpp} removes <code>prtgmpprobe</code>, its configuration with the NATS CA, and the package source. Both start off. <a href="@trusted-cas">Trusted CAs</a> stay on the host; take them off the probe first if they should no longer apply there.</p>',
          ),
          image: 'probes-unenroll-dialog',
          alt: L(
            'Der Dialog zum Ausbinden mit den beiden Optionen zum Aufräumen',
            'The unenroll dialog with the two cleanup options',
          ),
          narrow: true,
        },
        {
          text: L(
            '<p>Bestätige mit {ui:probes.unenroll}. Die Seite des Jobs öffnet sich und zeigt jeden Schritt.</p>',
            '<p>Confirm with {ui:probes.unenroll}. The job page opens and shows every step.</p>',
          ),
        },
      ],
      after: L(
        `<h2>Was dabei passiert</h2>
<ul>
<li>Zuerst laufen die gewählten Aufräumschritte, solange die Probe noch erreichbar ist. Scheitert einer, bricht der Job ab und die Probe bleibt eingebunden.</li>
<li>Dann entfernt die Plattform den Management-Zugang auf der Probe und die Probe aus ihrer Verwaltung. Ist die Probe nicht erreichbar, bleibt der Zugang auf dem Host zurück, und das Protokoll sagt das.</li>
<li>Eine Probe im Overlay verliert ihren Tunnel.</li>
<li>Zuletzt wird das NATS-Konto der Probe gelöscht. Sie verliert damit ihre Verbindung und misst nicht mehr für PRTG. Nur das letzte verbliebene Konto bleibt bestehen, weil NATS eins braucht; das Protokoll warnt dann.</li>
</ul>`,
        `<h2>What happens</h2>
<ul>
<li>The cleanup steps you chose run first, while the probe can still be reached. If one fails, the job stops and the probe stays enrolled.</li>
<li>Then the platform removes the management access on the probe and the probe from its management. If the probe cannot be reached, the access stays behind on the host, and the log says so.</li>
<li>A probe on the overlay loses its tunnel.</li>
<li>Finally the probe's NATS account is deleted. The probe loses its connection with it and no longer measures for PRTG. Only the last remaining account is kept, because NATS needs one; the log then warns.</li>
</ul>`,
      ),
      notes: [
        L(
          'In PRTG ändert die Plattform nichts. Das Objekt der Probe bleibt dort stehen, bis du es selbst löschst.',
          'The platform changes nothing in PRTG. The probe\'s object stays there until you delete it yourself.',
        ),
        L(
          'Bindest du denselben Host später wieder ein, bekommt er einen neuen PRTG Access Key, den du wie bei einer neuen Probe in PRTG einträgst und genehmigst.',
          'If you enroll the same host again later, it gets a new PRTG access key, which you add and approve in PRTG as for a new probe.',
        ),
        L(
          'Wählst du nur {ui:probes.cleanup.uninstallMpp}, bleiben die Sensoren als Dienste zurück, die niemand mehr aufruft.',
          'If you choose only {ui:probes.cleanup.uninstallMpp}, the sensors stay behind as services nothing calls any more.',
        ),
      ],
      related: ['enroll-a-probe', 'remove-sensors', 'follow-jobs'],
    },
  ],
}

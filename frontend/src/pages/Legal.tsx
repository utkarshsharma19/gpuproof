import { Page } from "../components/Layout";
import { Callout, Card } from "../components/ui";

export default function Legal() {
  return (
    <Page title="Terms, privacy and AI disclaimer" sub="Plain-language draft for the hackathon demo.">
      <Card>
        <div className="prose">
          <Callout tone="warn">This is a draft written for a demo. It is not legal advice and has not been reviewed by a lawyer. A real launch needs proper terms for each place GPUProof operates.</Callout>

          <h2>1. What GPUProof is</h2>
          <p>GPUProof is a marketplace where GPU owners list cards to rent or sell, and renters or buyers find them. Each listing has a health report written by an AI model and checked by code against the GPU's own telemetry. In this demo nothing is paid, shipped, rented or applied to a real machine.</p>

          <h2>2. The AI health report is information, not a warranty</h2>
          <ul>
            <li>The report is an opinion based on the data the owner shared. It can be wrong or incomplete.</li>
            <li>Every number the AI cites is checked by code against the raw data. Claims that do not match are removed before you see them.</li>
            <li>Fields a GPU's tools cannot measure are marked “not measured” and are never guessed.</li>
            <li>Any warranty comes from the owner's SLA, not from GPUProof or the AI.</li>
            <li>Price history on this demo is simulated. Earnings estimates are not financial advice.</li>
          </ul>

          <h2>3. Service level agreements</h2>
          <ul>
            <li>An SLA is drafted automatically from the listing when a GPU is rented. Either side may edit it before signing.</li>
            <li>Any edit clears both signatures. A signature binds to a SHA-256 fingerprint of the exact terms, so nobody is held to terms they did not see.</li>
            <li>Once both sides sign, the terms are locked.</li>
            <li>Breaches are decided by code from the telemetry. The AI only explains them. Service credits are computed from the agreed percentages and cap.</li>
            <li>Uptime is estimated from bus-drop events until a heartbeat monitor exists, and is labeled “estimated”.</li>
            <li>Governing law, dispute resolution and liability caps are terms the two parties agree on in each SLA.</li>
          </ul>

          <h2>4. Network rules</h2>
          <ul>
            <li>The owner sets security rules and the limits of what a renter may open. Owner rules always win.</li>
            <li>Renter rules are checked against those limits by code. AI output never decides access.</li>
            <li>In this demo the result is a preview. Nothing is applied to a real firewall.</li>
          </ul>

          <h2>5. Owners' responsibilities</h2>
          <ul>
            <li>List only machines you own, or physical hardware you lease under a contract that allows renting it out. Cloud servers (AWS, Google Cloud, Azure, RunPod, Vast.ai and similar), Colab and Kaggle can only be test machines: they belong to the provider.</li>
            <li>GPUProof checks this. On the machine, the agent looks for signs of a rented cloud server: a cloud metadata service, the cloud's setup tool, cloud network cards, or internet traffic routed through a tunnel or VPN. On our servers, the addresses the machine uses (to reach us, and for renters to reach it) are matched against published cloud IP ranges and network ownership data. Cloud machines can only be test machines; machines on hosting networks or behind tunnels are checked by an admin before listing. False ownership statements end the account.</li>
            <li>Upload telemetry only from GPUs you own or are allowed to share, and only data you have the right to share.</li>
            <li>Do not edit logs to hide faults. Tampering can void an SLA.</li>
          </ul>

          <h2>6. Privacy and data</h2>
          <ul>
            <li>We store: username, role, a salted scrypt password hash, rentals, SLAs, rule changes and an audit log of account actions.</li>
            <li>GPU serial numbers and UUIDs from logs are hashed and never stored in plain form.</li>
            <li>Telemetry is used only to check health and SLAs, and is shown only to the owner, the renter of that GPU and admins. It is not sold.</li>
            <li>When live AI mode is on, telemetry text and network rule text are sent to the AI model provider (Meta Muse Ember) to produce reports. The demo market data is synthetic.</li>
            <li>We record the IP address each agent connects from, to check who owns the network. The check runs on our servers; the address is not sent to any other service.</li>
            <li>Data we use from others: GPU rental prices from GetDeploying (CC BY 4.0); cloud providers' published IP ranges; IPtoASN network data (public domain).</li>
            <li>Sessions use an HttpOnly, SameSite=Strict cookie that expires after 12 hours. No third-party trackers or ads.</li>
            <li>You can ask an admin to delete your account and data. Audit entries needed for disputes may be kept for a limited time.</li>
          </ul>

          <h2>7. Security</h2>
          <ul>
            <li>Every write request needs a CSRF header that other sites cannot send. Every endpoint checks your role and that you are a party to what you touch.</li>
            <li>A strict Content-Security-Policy blocks inline and third-party scripts.</li>
            <li>Model spending has a hard budget guard in code.</li>
          </ul>

          <h2>8. Acceptable use</h2>
          <p>Do not use rented GPUs for illegal activity, attacks on other systems, or to break export-control or sanctions rules. Owners may end a rental that breaks these rules.</p>
        </div>
      </Card>
    </Page>
  );
}

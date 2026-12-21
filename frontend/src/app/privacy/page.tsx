import { LegalPage } from '@/components/LegalPage';

export const metadata = { title: 'Privacy · Agentix' };

export default function PrivacyPage() {
  return (
    <LegalPage title="Privacy" updated="21 December 2026">
      <p>This page explains what happens to your data when you use Agentix. In short: the desktop app keeps your files, results and account on your own computer.</p>

      <h2>Desktop app</h2>
      <ul>
        <li>Files you add, the results computed from them, your chats, and your account are stored in the Agentix data folder on your computer.</li>
        <li>The engine accepts connections only from your own computer, and only from the Agentix window (it checks a secret created each time the app starts).</li>
        <li>The assistant uses a local model through Ollama. Nothing you type is sent elsewhere unless you add a cloud provider key in Settings and choose that provider.</li>
        <li>If you do choose a cloud provider, the question and the context Agentix attaches to it are sent to that provider and handled under its own privacy policy.</li>
        <li>Agentix does not send usage analytics or crash reports. Crash reporting runs only if whoever installs it sets it up on purpose.</li>
      </ul>

      <h2>Web version</h2>
      <ul>
        <li>If you sign in to a hosted web version, your files and results are stored on the server that runs it, under the control of whoever operates that server.</li>
        <li>Signing in with Google shares your name and email address with that server.</li>
      </ul>

      <h2>Deleting your data</h2>
      <ul>
        <li>Delete a dataset or document from the Data Dock or Documents page; its files and results are removed.</li>
        <li>To remove everything, quit the app and delete the Agentix data folder (Settings can open it for you).</li>
      </ul>

      <h2>Questions</h2>
      <p>Contact the person or organisation that gave you Agentix, or open an issue in the project repository.</p>
    </LegalPage>
  );
}

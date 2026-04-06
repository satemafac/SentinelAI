import { RunConsole } from "@/components/run-console";

type RunPageProps = {
  params: Promise<{ id: string }>;
};

export default async function RunPage({ params }: RunPageProps) {
  const { id } = await params;

  return <RunConsole runId={id} />;
}

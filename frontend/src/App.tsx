import React, { useCallback, useEffect, useState } from "react";
import { api } from "./api/client";
import { AddAgentModal } from "./components/AddAgentModal";
import { NewGroupModal } from "./components/NewGroupModal";
import { NewTaskModal } from "./components/NewTaskModal";
import { ProfileModal } from "./components/ProfileModal";
import { SessionModal } from "./components/SessionModal";
import { TopBar } from "./components/TopBar";
import type {
  ActiveView,
  AdapterHealth,
  AgentRecord,
  ConversationRecord,
  HumanProfileRecord,
  LiveRunSnapshot,
  MessageRecord,
  ReviewRecord,
  RunRecord,
  TaskRecord,
} from "./types";
import { ActivityView } from "./views/ActivityView";
import { MessagesView } from "./views/MessagesView";
import { ObserverView } from "./views/ObserverView";

export const App: React.FC = () => {
  const [activeView, setActiveView] = useState<ActiveView>("messages");
  const [theme, setTheme] = useState<"dark" | "light">("dark");

  const [adapters, setAdapters] = useState<AdapterHealth[]>([]);
  const [agents, setAgents] = useState<AgentRecord[]>([]);
  const [humanProfile, setHumanProfile] = useState<HumanProfileRecord | null>(null);
  const [conversations, setConversations] = useState<ConversationRecord[]>([]);
  const [observerConvs, setObserverConvs] = useState<ConversationRecord[]>([]);
  const [tasks, setTasks] = useState<TaskRecord[]>([]);
  const [reviews, setReviews] = useState<ReviewRecord[]>([]);
  const [runs, setRuns] = useState<RunRecord[]>([]);
  const [liveRuns, setLiveRuns] = useState<Record<string, LiveRunSnapshot>>({});

  const [selectedHumanConvId, setSelectedHumanConvId] = useState<string | null>(null);
  const [selectedObserverConvId, setSelectedObserverConvId] = useState<string | null>(null);
  const [humanMessages, setHumanMessages] = useState<MessageRecord[]>([]);
  const [observerMessages, setObserverMessages] = useState<MessageRecord[]>([]);

  const [sessionModalAgent, setSessionModalAgent] = useState<AgentRecord | null>(null);
  const [profileModalTarget, setProfileModalTarget] = useState<
    { kind: "agent"; agent: AgentRecord } | { kind: "human" } | null
  >(null);
  const [showNewGroup, setShowNewGroup] = useState(false);
  const [showNewTask, setShowNewTask] = useState(false);
  const [showAddAgent, setShowAddAgent] = useState(false);

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
  }, [theme]);

  const refreshAll = useCallback(async () => {
    const [adp, agt, hprof, convs, obs, tsk, rev, rns, live] = await Promise.all([
      api.listAdapters(),
      api.listAgents(),
      api.getHumanProfile(),
      api.listConversations(),
      api.listObserverConversations(),
      api.listTasks(),
      api.listReviews(),
      api.listRuns(),
      api.listLiveRuns(),
    ]);
    setAdapters(adp);
    setAgents(agt);
    setHumanProfile(hprof);
    setConversations(convs);
    setObserverConvs(obs);
    setTasks(tsk);
    setReviews(rev);
    setRuns(rns);
    setLiveRuns(() => {
      const next: Record<string, LiveRunSnapshot> = {};
      for (const item of live) {
        next[item.run_id] = item;
      }
      return next;
    });
    setSelectedHumanConvId((prev) => {
      if (prev) return prev;
      const watercooler = convs.find((c) => c.kind === "channel" && c.title === "watercooler");
      return watercooler?.id ?? convs[0]?.id ?? null;
    });
    setSelectedObserverConvId((prev) => prev ?? obs[0]?.id ?? null);
  }, []);

  useEffect(() => {
    void refreshAll();
  }, [refreshAll]);

  useEffect(() => {
    if (!selectedHumanConvId) {
      setHumanMessages([]);
      return;
    }
    api
      .listMessages(selectedHumanConvId)
      .then(setHumanMessages)
      .catch(() => setHumanMessages([]));
  }, [selectedHumanConvId]);

  useEffect(() => {
    if (!selectedObserverConvId) {
      setObserverMessages([]);
      return;
    }
    api
      .listObserverMessages(selectedObserverConvId)
      .then(setObserverMessages)
      .catch(() => setObserverMessages([]));
  }, [selectedObserverConvId]);

  useEffect(() => {
    const es = new EventSource("/api/events");

    const onMessageCreated = (evt: MessageEvent) => {
      try {
        const parsed = JSON.parse(evt.data) as { payload?: MessageRecord };
        const msg = parsed.payload;
        if (!msg) return;

        setHumanMessages((prev) => {
          if (msg.conversation_id !== selectedHumanConvId) return prev;
          if (prev.some((m) => m.id === msg.id)) return prev;
          return [...prev, msg];
        });
        setObserverMessages((prev) => {
          if (msg.conversation_id !== selectedObserverConvId) return prev;
          if (prev.some((m) => m.id === msg.id)) return prev;
          return [...prev, msg];
        });
        void api.listConversations().then(setConversations);
        void api.listObserverConversations().then((obs) => {
          setObserverConvs(obs);
          setSelectedObserverConvId((prev) => prev ?? obs[0]?.id ?? null);
        });
      } catch {
        // Ignore malformed SSE frames.
      }
    };

    const onRunProgress = (evt: MessageEvent) => {
      try {
        const parsed = JSON.parse(evt.data) as { payload?: LiveRunSnapshot };
        const snap = parsed.payload;
        if (!snap?.run_id) return;
        setLiveRuns((prev) => ({ ...prev, [snap.run_id]: snap }));
      } catch {
        // Ignore malformed SSE frames.
      }
    };

    const onRunProgressEnded = (evt: MessageEvent) => {
      try {
        const parsed = JSON.parse(evt.data) as { payload?: { run_id?: string } };
        const runId = parsed.payload?.run_id;
        if (!runId) return;
        setLiveRuns((prev) => {
          if (!(runId in prev)) return prev;
          const next = { ...prev };
          delete next[runId];
          return next;
        });
      } catch {
        // Ignore malformed SSE frames.
      }
    };

    const onStateChange = () => {
      void refreshAll();
    };

    es.addEventListener("message.created", onMessageCreated);
    es.addEventListener("run.progress", onRunProgress);
    es.addEventListener("run.progress.ended", onRunProgressEnded);
    es.addEventListener("agent.updated", onStateChange);
    es.addEventListener("profile.updated", onStateChange);
    es.addEventListener("run.updated", onStateChange);
    es.addEventListener("task.updated", onStateChange);
    es.addEventListener("review.updated", onStateChange);
    es.addEventListener("conversation.updated", onStateChange);

    return () => {
      es.close();
    };
  }, [refreshAll, selectedHumanConvId, selectedObserverConvId]);

  const handleSendMessage = async (
    conversationId: string,
    content: string,
    parentMessageId?: string | null
  ) => {
    const msg = await api.postMessage(conversationId, content, parentMessageId);
    setHumanMessages((prev) => (prev.some((m) => m.id === msg.id) ? prev : [...prev, msg]));
    const updatedConvs = await api.listConversations();
    setConversations(updatedConvs);
  };

  const runningCount = agents.filter((a) => a.status === "running").length;
  const errorCount = agents.filter((a) => a.status === "error").length;
  const defaultRepo = agents[0]?.bound_workspace_path ?? "";

  const resolvedProfileModal =
    profileModalTarget?.kind === "agent"
      ? {
          kind: "agent" as const,
          agent: agents.find((a) => a.id === profileModalTarget.agent.id) ?? profileModalTarget.agent,
        }
      : profileModalTarget?.kind === "human" && humanProfile
      ? { kind: "human" as const, profile: humanProfile }
      : null;

  return (
    <div className="app-shell">
      <TopBar
        activeView={activeView}
        onSelectView={setActiveView}
        observerCount={observerConvs.length}
        runningCount={runningCount}
        errorCount={errorCount}
        theme={theme}
        onToggleTheme={() => setTheme((t) => (t === "dark" ? "light" : "dark"))}
      />

      {activeView === "messages" && (
        <MessagesView
          agents={agents}
          humanProfile={humanProfile}
          conversations={conversations}
          selectedId={selectedHumanConvId}
          messages={humanMessages}
          liveRuns={Object.values(liveRuns)}
          onSelectConversation={setSelectedHumanConvId}
          onSendMessage={handleSendMessage}
          onOpenNewGroup={() => setShowNewGroup(true)}
          onOpenAddAgent={() => setShowAddAgent(true)}
          onOpenSessionModal={setSessionModalAgent}
          onOpenAgentProfile={(agent) => setProfileModalTarget({ kind: "agent", agent })}
          onOpenHumanProfile={() => setProfileModalTarget({ kind: "human" })}
        />
      )}

      {activeView === "observer" && (
        <ObserverView
          agents={agents}
          conversations={observerConvs}
          selectedId={selectedObserverConvId}
          messages={observerMessages}
          liveRuns={Object.values(liveRuns)}
          onSelectConversation={setSelectedObserverConvId}
          onOpenAgentProfile={(agent) => setProfileModalTarget({ kind: "agent", agent })}
        />
      )}

      {activeView === "activity" && (
        <ActivityView
          adapters={adapters}
          agents={agents}
          tasks={tasks}
          reviews={reviews}
          runs={runs}
          liveRuns={Object.values(liveRuns)}
          onOpenSessionModal={setSessionModalAgent}
          onOpenAgentProfile={(agent) => setProfileModalTarget({ kind: "agent", agent })}
          onOpenAddAgent={() => setShowAddAgent(true)}
          onOpenNewTask={() => setShowNewTask(true)}
          onOpenObserverThread={(convId) => {
            setSelectedObserverConvId(convId);
            setActiveView("observer");
          }}
          onRefreshAll={refreshAll}
        />
      )}

      {sessionModalAgent && (
        <SessionModal
          agent={sessionModalAgent}
          onClose={() => setSessionModalAgent(null)}
          onUpdated={() => {
            void refreshAll();
          }}
        />
      )}

      {resolvedProfileModal && (
        <ProfileModal
          target={resolvedProfileModal}
          onClose={() => setProfileModalTarget(null)}
          onUpdated={refreshAll}
          onPersonalized={(agent) => {
            const dm = conversations.find(
              (c) =>
                c.kind === "dm" &&
                c.participants.some((p) => p.participant_id === agent.id)
            );
            if (dm) {
              setSelectedHumanConvId(dm.id);
              setActiveView("messages");
            }
          }}
        />
      )}

      {showNewGroup && (
        <NewGroupModal
          agents={agents}
          onClose={() => setShowNewGroup(false)}
          onCreated={(conv) => {
            setConversations((prev) => [conv, ...prev]);
            setSelectedHumanConvId(conv.id);
            setActiveView("messages");
          }}
        />
      )}

      {showAddAgent && (
        <AddAgentModal
          adapters={adapters}
          existingAgents={agents}
          defaultWorkspace={defaultRepo}
          onClose={() => setShowAddAgent(false)}
          onCreated={() => {
            void refreshAll();
          }}
        />
      )}

      {showNewTask && (
        <NewTaskModal
          agents={agents}
          defaultRepoPath={defaultRepo}
          onClose={() => setShowNewTask(false)}
          onCreated={(task) => {
            void refreshAll();
            if (task.conversation_id) {
              setSelectedHumanConvId(task.conversation_id);
              setActiveView("messages");
            }
          }}
        />
      )}
    </div>
  );
};

CREATE TABLE "skill_research" (
	"id" uuid PRIMARY KEY NOT NULL,
	"org_id" uuid NOT NULL,
	"agent_id" uuid,
	"run_id" uuid,
	"owner_user_id" text,
	"target_skill_id" uuid,
	"title" text NOT NULL,
	"material" text NOT NULL,
	"material_sha256" text NOT NULL,
	"sources" jsonb DEFAULT '[]'::jsonb NOT NULL,
	"state" text DEFAULT 'private' NOT NULL,
	"released_at" timestamp with time zone,
	"released_by_user_id" text,
	"review" jsonb,
	"candidate_skill_id" uuid,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL,
	"updated_at" timestamp with time zone DEFAULT now() NOT NULL
);
--> statement-breakpoint
ALTER TABLE "agents" ADD COLUMN "skill_canary" boolean DEFAULT false NOT NULL;--> statement-breakpoint
ALTER TABLE "organization_settings" ADD COLUMN "skill_release_gate" boolean DEFAULT false NOT NULL;--> statement-breakpoint
ALTER TABLE "skills" ADD COLUMN "release" text DEFAULT 'stable' NOT NULL;--> statement-breakpoint
ALTER TABLE "skills" ADD COLUMN "release_record" jsonb;--> statement-breakpoint
ALTER TABLE "skill_research" ADD CONSTRAINT "skill_research_org_id_organizations_id_fk" FOREIGN KEY ("org_id") REFERENCES "public"."organizations"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "skill_research" ADD CONSTRAINT "skill_research_agent_id_agents_id_fk" FOREIGN KEY ("agent_id") REFERENCES "public"."agents"("id") ON DELETE set null ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "skill_research" ADD CONSTRAINT "skill_research_owner_user_id_users_id_fk" FOREIGN KEY ("owner_user_id") REFERENCES "public"."users"("id") ON DELETE set null ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "skill_research" ADD CONSTRAINT "skill_research_target_skill_id_skills_id_fk" FOREIGN KEY ("target_skill_id") REFERENCES "public"."skills"("id") ON DELETE set null ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "skill_research" ADD CONSTRAINT "skill_research_released_by_user_id_users_id_fk" FOREIGN KEY ("released_by_user_id") REFERENCES "public"."users"("id") ON DELETE set null ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "skill_research" ADD CONSTRAINT "skill_research_candidate_skill_id_skills_id_fk" FOREIGN KEY ("candidate_skill_id") REFERENCES "public"."skills"("id") ON DELETE set null ON UPDATE no action;--> statement-breakpoint
CREATE INDEX "skill_research_org_id_state_index" ON "skill_research" USING btree ("org_id","state");
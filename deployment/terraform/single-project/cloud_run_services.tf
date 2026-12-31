# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# Companion Cloud Run services for the Travel Planner Agent:
# 1. Private User & Trip MCP Server (SQLite persisted via GCS FUSE volume, max 1 instance)
# 2. React + Vite Frontend + Authenticated Agent Engine BFF Proxy

resource "google_artifact_registry_repository" "travel_planner" {
  project       = var.project_id
  location      = var.region
  repository_id = "${var.project_name}-containers"
  description   = "Container images for Travel Planner MCP server and React frontend"
  format        = "DOCKER"

  depends_on = [google_project_service.services]
}

resource "google_storage_bucket" "mcp_sqlite_bucket" {
  project                     = var.project_id
  name                        = "${var.project_id}-${var.project_name}-mcp-data"
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = false

  depends_on = [google_project_service.services]
}

resource "google_service_account" "mcp_server_sa" {
  project      = var.project_id
  account_id   = "${var.project_name}-mcp-sa"
  display_name = "Travel Planner MCP Server Service Account"

  depends_on = [google_project_service.services]
}

resource "google_storage_bucket_iam_member" "mcp_sqlite_bucket_access" {
  bucket = google_storage_bucket.mcp_sqlite_bucket.name
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${google_service_account.mcp_server_sa.email}"
}

resource "google_service_account" "frontend_sa" {
  project      = var.project_id
  account_id   = "${var.project_name}-web-sa"
  display_name = "Travel Planner Frontend BFF Service Account"

  depends_on = [google_project_service.services]
}

resource "google_project_iam_member" "frontend_vertex_user" {
  project = var.project_id
  role    = "roles/aiplatform.user"
  member  = "serviceAccount:${google_service_account.frontend_sa.email}"
}

resource "google_cloud_run_v2_service" "mcp_server" {
  count = var.mcp_server_image != "" ? 1 : 0

  project  = var.project_id
  name     = "${var.project_name}-mcp"
  location = var.region
  ingress  = "INGRESS_TRAFFIC_ALL"

  template {
    service_account = google_service_account.mcp_server_sa.email
    scaling {
      min_instance_count = 0
      # Single-writer guarantee for SQLite on GCS FUSE
      max_instance_count = 1
    }

    volumes {
      name = "sqlite-data"
      gcs {
        bucket    = google_storage_bucket.mcp_sqlite_bucket.name
        read_only = false
      }
    }

    containers {
      image = var.mcp_server_image
      ports {
        container_port = 8080
      }

      env {
        name  = "SQLITE_DB_PATH"
        value = "/data/travel_planner.db"
      }

      volume_mounts {
        name       = "sqlite-data"
        mount_path = "/data"
      }

      startup_probe {
        http_get {
          path = "/health"
        }
      }

      liveness_probe {
        http_get {
          path = "/health"
        }
      }
    }
  }

  depends_on = [
    google_project_service.services,
    google_storage_bucket_iam_member.mcp_sqlite_bucket_access,
  ]
}

resource "google_cloud_run_v2_service" "frontend" {
  count = var.frontend_image != "" ? 1 : 0

  project  = var.project_id
  name     = "${var.project_name}-web"
  location = var.region
  ingress  = "INGRESS_TRAFFIC_ALL"

  template {
    service_account = google_service_account.frontend_sa.email
    scaling {
      min_instance_count = 0
      max_instance_count = 5
    }

    containers {
      image = var.frontend_image
      ports {
        container_port = 8080
      }

      env {
        name  = "AGENT_ENGINE_RESOURCE_NAME"
        value = google_vertex_ai_reasoning_engine.app.id
      }

      env {
        name  = "GOOGLE_CLOUD_AGENT_ENGINE_LOCATION"
        value = var.region
      }

      startup_probe {
        http_get {
          path = "/api/health"
        }
      }
    }
  }

  depends_on = [
    google_project_service.services,
    google_vertex_ai_reasoning_engine.app,
  ]
}

resource "google_cloud_run_v2_service_iam_member" "frontend_public" {
  count = var.frontend_image != "" && var.frontend_allow_unauthenticated ? 1 : 0

  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.frontend[0].name
  role     = "roles/run.invoker"
  member   = "allUsers"
}

output "artifact_registry_repository" {
  description = "Artifact Registry repository path for MCP server and frontend images."
  value       = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.travel_planner.repository_id}"
}

output "mcp_server_url" {
  description = "Private Cloud Run URL for the User & Trip MCP Server."
  value       = length(google_cloud_run_v2_service.mcp_server) > 0 ? google_cloud_run_v2_service.mcp_server[0].uri : ""
}

output "frontend_url" {
  description = "Cloud Run URL for the Travel Planner React + Vite web frontend."
  value       = length(google_cloud_run_v2_service.frontend) > 0 ? google_cloud_run_v2_service.frontend[0].uri : ""
}

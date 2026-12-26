"""Technologies job postings ask for, for scoring the ones a user doesn't have (classify):
each entry is the name shown, then other ways postings write it. Matched as skills are
(whole words; a name with a capital letter exactly), so words that are also ordinary
English ("Go", "Swift", "Chef", "Vault" at the start of a sentence) are written as postings
unambiguously do ("Golang") or left out."""

TECH: list[tuple[str, ...]] = [
    # Languages
    ("Java",), ("Kotlin",), ("Scala",), ("Clojure",), ("Groovy",),
    ("Python",), ("Ruby",), ("PHP",), ("Perl",), ("Elixir",), ("Erlang",), ("Haskell",),
    ("C#", "C Sharp"), ("C++", "CPP"), ("Golang",), ("Objective-C",), ("TypeScript",),
    ("JavaScript",), ("Dart",), ("R language",),
    ("MATLAB",), ("COBOL",), ("Fortran",), ("Solidity",), ("Lua",),
    # Front end and mobile
    ("React", "React.js", "ReactJS"), ("Angular", "AngularJS"), ("Vue", "Vue.js", "VueJS"),
    ("Svelte",), ("Next.js", "NextJS"), ("jQuery",), ("Redux",), ("Tailwind",),
    ("React Native",), ("Flutter",), ("SwiftUI",), ("Android",), ("iOS",), ("Xamarin",),
    # Back end frameworks and platforms
    ("Spring Boot",), ("Django",), ("Flask",), ("FastAPI",), ("Rails", "Ruby on Rails"),
    ("Laravel",), ("Express.js", "ExpressJS"), ("NestJS",), ("Node.js", "NodeJS"),
    (".NET", "ASP.NET", "dotnet"), ("Quarkus",), ("Micronaut",), ("gRPC",), ("GraphQL",),
    # Data stores and search
    ("PostgreSQL", "Postgres"), ("MySQL",), ("MariaDB",), ("SQL Server", "MSSQL"),
    ("Oracle Database",), ("SQLite",), ("MongoDB",), ("Cassandra",), ("DynamoDB",),
    ("Redis",), ("Couchbase",), ("CouchDB",), ("Neo4j",), ("Cosmos DB", "CosmosDB"),
    ("Spanner",), ("Bigtable",), ("Elasticsearch",), ("OpenSearch",), ("Solr",), ("Lucene",),
    ("Datomic",), ("ClickHouse",), ("TimescaleDB",), ("InfluxDB",), ("Pinecone",),
    ("Weaviate",), ("pgvector",), ("Milvus",),
    # Data engineering and analytics
    ("Spark", "PySpark", "Apache Spark"), ("Hadoop",), ("Flink",),
    ("Kafka",), ("Kinesis",), ("RabbitMQ",), ("Airflow",), ("Dagster",),
    ("dbt",), ("Snowflake",), ("BigQuery",), ("Redshift",), ("Databricks",),
    ("Fivetran",), ("Looker",), ("Tableau",), ("Power BI", "PowerBI"),
    ("ETL",), ("Informatica",), ("SSIS",),
    # Cloud and infrastructure
    ("AWS",), ("GCP", "Google Cloud"), ("Azure",), ("OCI", "Oracle Cloud"), ("Kubernetes",),
    ("Docker",), ("Terraform",), ("Pulumi",), ("Ansible",), ("Istio",), ("OpenShift",),
    ("Jenkins",), ("CircleCI",), ("GitHub Actions",), ("GitLab CI",), ("ArgoCD", "Argo CD"),
    ("Bazel",), ("Gradle",), ("Maven",), ("Datadog",), ("Grafana",), ("Prometheus",),
    ("Splunk",), ("New Relic",), ("Honeycomb",), ("Linux",), ("Windows Server",),
    ("Salesforce",), ("SAP",), ("ServiceNow",), ("Dynamics 365",), ("SharePoint",),
    # Testing
    ("Selenium",), ("Cypress",), ("Playwright",), ("JUnit",), ("pytest",), ("Jest",),
    ("Appium",), ("LoadRunner",), ("JMeter",),
    # AI and ML
    ("PyTorch",), ("TensorFlow",), ("Keras",), ("scikit-learn", "sklearn"), ("Pandas",),
    ("NumPy",), ("Hugging Face", "HuggingFace"), ("LangChain",), ("LlamaIndex",),
    ("MLflow",), ("Kubeflow",), ("SageMaker",), ("Vertex AI",), ("CUDA",), ("RAG",),
    ("computer vision",), ("reinforcement learning",),
]

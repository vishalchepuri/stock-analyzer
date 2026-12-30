"""Compare a resume with a job post. No LLM: the same texts always give the same score.

How the score works:
1. Find known skills in the job text and in the resume (a list of about 120 skills, each
   with the other names people use, for example "k8s" for Kubernetes).
2. Alternatives such as "CloudFormation or Terraform" count once, and any one of them is enough.
3. A skill counts double when the job lists it under requirements or "must have".
4. score = weight of the job's skills that the resume has / weight of all the job's skills.
5. Experience is checked apart from the score: "3+ years" in the job against the most
   years the resume states.

The score tells you which skills to add or learn. It is not what a recruiter will decide.
"""

from __future__ import annotations

import re

# canonical name -> other ways to write it (regular expressions, matched as whole words, any case)
SKILLS: dict[str, list[str]] = {
    # cloud: AWS
    "AWS": [r"aws", r"amazon web services"],
    "AWS Lambda": [r"lambda"],
    "Amazon S3": [r"s3"],
    "DynamoDB": [r"dynamo ?db"],
    "API Gateway": [r"api gateway"],
    "EC2": [r"ec2"],
    "ECS": [r"ecs", r"fargate"],
    "EKS": [r"eks"],
    "RDS": [r"rds", r"aurora"],
    "CloudFormation": [r"cloud ?formation"],
    "AWS CDK": [r"cdk"],
    "CloudWatch": [r"cloud ?watch"],
    "IAM": [r"iam"],
    "SQS": [r"sqs"],
    "SNS": [r"sns"],
    "Step Functions": [r"step functions"],
    "EventBridge": [r"event ?bridge"],
    "Kinesis": [r"kinesis"],
    "VPC": [r"vpc"],
    "AWS Bedrock": [r"bedrock"],
    "AWS certification": [r"aws certified", r"aws developer associate", r"developer associate", r"solutions architect associate"],
    # other clouds
    "Azure": [r"azure"],
    "GCP": [r"gcp", r"google cloud"],
    # languages
    "Python": [r"python"],
    "Java": [r"java(?!\s*script)"],
    "JavaScript": [r"javascript", r"js", r"es6"],
    "TypeScript": [r"typescript", r"ts"],
    "Go": [r"golang", r"go lang"],
    "C#": [r"c#", r"\.net", r"dotnet"],
    "C++": [r"c\+\+"],
    "Kotlin": [r"kotlin"],
    "Rust": [r"rust"],
    "SQL": [r"sql"],
    "Bash": [r"bash", r"shell scripting"],
    # backend
    "Spring Boot": [r"spring ?boot", r"spring"],
    "Node.js": [r"node\.?js", r"node"],
    "Express": [r"express(?:\.js)?"],
    "Django": [r"django"],
    "Flask": [r"flask"],
    "FastAPI": [r"fast ?api"],
    "REST APIs": [r"rest(?:ful)?(?: apis?)?", r"rest api"],
    "GraphQL": [r"graphql"],
    "gRPC": [r"grpc"],
    "Microservices": [r"micro-?services?"],
    "Serverless": [r"serverless"],
    "Event-driven design": [r"event-driven", r"event driven"],
    # data
    "PostgreSQL": [r"postgres(?:ql)?"],
    "MySQL": [r"mysql"],
    "MongoDB": [r"mongo(?:db)?"],
    "Redis": [r"redis"],
    "Kafka": [r"kafka"],
    "RabbitMQ": [r"rabbitmq"],
    "Elasticsearch": [r"elastic ?search", r"opensearch"],
    "Spark": [r"spark", r"pyspark"],
    "Airflow": [r"airflow"],
    "Pandas": [r"pandas"],
    # devops
    "Docker": [r"docker", r"containers?"],
    "Kubernetes": [r"kubernetes", r"k8s"],
    "Terraform": [r"terraform"],
    "Ansible": [r"ansible"],
    "Jenkins": [r"jenkins"],
    "GitHub Actions": [r"github actions"],
    "CI/CD": [r"ci/cd", r"ci-cd", r"continuous integration", r"continuous delivery", r"cicd"],
    "Git": [r"git(?!hub|lab)"],
    "Linux": [r"linux", r"unix"],
    "Nginx": [r"nginx"],
    "Monitoring": [r"monitoring", r"observability", r"prometheus", r"grafana", r"datadog"],
    # frontend
    "React": [r"react(?:\.?js)?"],
    "Angular": [r"angular"],
    "Vue": [r"vue(?:\.?js)?"],
    "Redux": [r"redux"],
    "HTML": [r"html5?"],
    "CSS": [r"css3?", r"tailwind"],
    "Jest": [r"jest"],
    # AI
    "LLM APIs": [r"llms?", r"large language models?", r"openai", r"gemini", r"claude"],
    "RAG": [r"rag", r"retrieval[- ]augmented"],
    "AI agents": [r"agents?", r"agentic"],
    "MCP": [r"mcp", r"model context protocol"],
    "Vector databases": [r"vector (?:databases?|db|stores?)", r"pinecone", r"faiss", r"chroma"],
    "Prompt engineering": [r"prompt engineering", r"prompting"],
    "LangChain": [r"langchain", r"langgraph"],
    "Machine learning": [r"machine learning", r"ml", r"scikit-learn", r"sklearn"],
    "Deep learning": [r"deep learning", r"pytorch", r"tensorflow"],
    "LLM evaluation": [r"evaluations?", r"evals"],
    # practices
    "Unit testing": [r"unit tests?", r"pytest", r"junit", r"tdd", r"testing"],
    "Agile": [r"agile", r"scrum"],
    "System design": [r"system design"],
}

_PATTERNS = {
    skill: re.compile(r"(?<![\w+#.])(?:" + "|".join(aliases) + r")(?![\w+#])", re.IGNORECASE)
    for skill, aliases in SKILLS.items()
}
_REQUIRED_HEADER = re.compile(r"(requirements?|required|must[- ]have|you have|qualifications|what you need)", re.I)
_NICE_HEADER = re.compile(r"(nice[- ]to[- ]have|bonus|preferred|good to have|plus)", re.I)
_YEARS = re.compile(r"(\d{1,2})\s*\+?\s*(?:-\s*\d{1,2}\s*)?(?:years?|yrs?)", re.I)


def find_skills(text: str) -> set[str]:
    return {skill for skill, pattern in _PATTERNS.items() if pattern.search(text or "")}


def job_requirements(job_text: str) -> list[tuple[frozenset[str], int]]:
    """The job's skills as (group, weight). A group is one skill, or alternatives such as
    "CloudFormation or Terraform", where having any one of them is enough.
    Weight 2 for a requirements part, 1 for nice-to-have or anywhere else."""
    groups: dict[frozenset[str], int] = {}
    section = "other"
    for line in re.split(r"[\n.;]", job_text or ""):
        if _NICE_HEADER.search(line):
            section = "nice"
        elif _REQUIRED_HEADER.search(line):
            section = "required"
        weight = 2 if section == "required" else 1
        for part in re.split(r",|:|\band\b|\(|\)", line):
            skills = find_skills(part)
            if not skills:
                continue
            if re.search(r"\bor\b|/", part) and len(skills) > 1:
                units = [frozenset(skills)]
            else:
                units = [frozenset([s]) for s in skills]
            for unit in units:
                groups[unit] = max(groups.get(unit, 0), weight)
    # a skill asked for on its own is not also an alternative
    singles = {next(iter(g)) for g in groups if len(g) == 1}
    return [(g, w) for g, w in groups.items() if len(g) == 1 or not (g & singles)]


def _label(group: frozenset[str]) -> str:
    return " or ".join(sorted(group))


def years_required(job_text: str) -> int | None:
    found = [int(n) for n in _YEARS.findall(job_text or "") if 0 < int(n) <= 30]
    return min(found) if found else None


def years_in_resume(resume_text: str) -> int | None:
    found = [int(n) for n in _YEARS.findall(resume_text or "") if 0 < int(n) <= 50]
    return max(found) if found else None


def match(resume_text: str, job_text: str) -> dict:
    """Score 0-100 with the skills that match and the ones that are missing."""
    groups = job_requirements(job_text)
    have = find_skills(resume_text)
    if not groups:
        return {
            "score": None,
            "verdict": "No known skills found in the job text, so there is nothing to compare.",
            "matched": [], "missing_required": [], "missing_nice": [], "extra": sorted(have),
            "years_required": years_required(job_text), "years_in_resume": years_in_resume(resume_text),
        }
    total = sum(w for _, w in groups)
    got = sum(w for g, w in groups if g & have)
    score = round(100 * got / total)
    asked = set().union(*(g for g, _ in groups))
    missing_required = sorted(_label(g) for g, w in groups if w == 2 and not g & have)
    missing_nice = sorted(_label(g) for g, w in groups if w == 1 and not g & have)
    need, own = years_required(job_text), years_in_resume(resume_text)
    if score >= 75:
        verdict = "Strong match. Apply, and mention the matched skills near the top of the resume."
    elif score >= 50:
        verdict = "Partial match. Apply if the missing skills are ones you can show quickly, or add them if you have them."
    else:
        verdict = "Weak match. Only apply if you can honestly add several missing skills."
    if need and own is not None and own < need:
        verdict += f" The job asks for {need}+ years and the resume shows {own}."
    return {
        "score": score,
        "verdict": verdict,
        "matched": sorted(asked & have),
        "missing_required": missing_required,
        "missing_nice": missing_nice,
        "extra": sorted(have - asked),
        "years_required": need,
        "years_in_resume": own,
    }

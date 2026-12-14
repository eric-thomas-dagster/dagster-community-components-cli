section Section1;
shared Customers = let
    Source = Sql.Database("contoso-sql.database.windows.net", "AdventureWorksLT"),
    Data = Source{[Schema = "SalesLT", Item = "Customer"]}[Data]
in
    Data;

